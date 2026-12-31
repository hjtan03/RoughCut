"""Audio recorded on a separate mic (a DJI Mic's internal recording, a recorder in a pocket).

Each audio file in the footage folder is lined up with the clips it was recording during, by
cross-correlating it with the camera's own sound. Two stages:

1. Coarse, any offset: how loudness rises and falls in four frequency bands (100 values a second)
   is correlated over every possible shift at once. This does not care that the two mics sound
   different, and costs the same for an offset of five minutes as for one of five seconds.
2. Fine: the waveforms themselves are correlated (phase only) within 0.1 s of the coarse answer,
   which is exact to well under a millisecond.

`offset` is the time in the mic file at which the clip starts: mic time = clip time + offset.
It is negative when the mic was switched on after the camera.

Confidence is how far the best shift stands above what unrelated audio gives by chance. Below the
threshold the mic is not used, and that is reported rather than guessed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import audio as audio_mod
from . import cachefile, media
from .config import AUDIO_EXTENSIONS, SKIP_DIR_NAMES

log = logging.getLogger("roughcut")

SR = 16000
HOP = 160  # 10 ms
WIN = 400  # 25 ms
BANDS = ((150, 400), (400, 1000), (1000, 2200), (2200, 4500))
MIN_SCORE = 2.0  # best shift must stand this many times above chance
MIN_LEAD = 1.15  # ... and this far above the next best shift (repeating sounds, music)
MIN_OVERLAP_S = 2.0
FINE_WINDOW_S = 0.1
WEAK_SCORE = 1.25  # a weaker coarse answer is used only if the waveforms confirm it
FINE_SEGMENT_S = 10.0  # the fine stage reads stretches this long ...
FINE_SEGMENTS = 9  # ... up to this many, spread over the overlap
DRIFT_MIN_S = 60.0  # measure clock drift when the stretches span at least this long
MIC_VERSION = 1


@dataclass
class Sync:
    offset: float  # seconds into the mic file at which the clip starts
    score: float  # times above chance (>= MIN_SCORE to be used)
    lead: float  # best shift / next best shift
    overlap: float  # seconds of the clip the mic covers
    fine: bool = True  # False: the waveforms did not agree, offset is from the coarse stage (~5 ms)
    drift_ppm: float | None = None

    @property
    def ok(self) -> bool:
        """Used when the coarse stage is clear on its own, or is weaker (a short clip, or a mic that
        covers part of it) and the waveforms confirm it."""
        if self.overlap < MIN_OVERLAP_S or self.lead < MIN_LEAD:
            return False
        return self.score >= MIN_SCORE or (self.score >= WEAK_SCORE and self.fine)

    @property
    def confidence(self) -> str:
        if not self.ok:
            return "no match"
        return "high" if self.score >= 4.0 and self.lead >= 1.5 and self.fine else "medium"


# ------------------------------------------------------------------------------- the two stages


def onsets(x: np.ndarray) -> np.ndarray:
    """(bands, frames) float32: how much each band got louder in each 10 ms, normalised per band."""
    n = len(x) // HOP
    out = np.zeros((len(BANDS), max(n, 1)), np.float32)
    if n < 4:
        return out
    freqs = np.fft.rfftfreq(512, 1 / SR)
    masks = [(freqs >= lo) & (freqs < hi) for lo, hi in BANDS]
    window = np.hanning(WIN).astype(np.float32)
    pad = np.concatenate([x.astype(np.float32, copy=False), np.zeros(WIN, np.float32)])
    energy = np.zeros((len(BANDS), n), np.float32)
    for start in range(0, n, 6000):  # 60 s at a time keeps memory flat
        stop = min(n, start + 6000)
        idx = np.arange(start, stop)[:, None] * HOP + np.arange(WIN)[None, :]
        power = np.abs(np.fft.rfft(pad[idx] * window, 512, axis=1)) ** 2
        for b, mask in enumerate(masks):
            energy[b, start:stop] = power[:, mask].sum(axis=1)
    for b in range(len(BANDS)):
        e = energy[b]
        # Ignore the background: anything 40 dB under the loud parts, and steady noise (hiss, traffic),
        # whose frame-to-frame flicker would otherwise count as much as speech does.
        floor = max(float(np.percentile(e, 95)) * 1e-4, 4.0 * float(np.percentile(e, 20))) + 1e-12
        rise = np.maximum(np.diff(np.log(e + floor), prepend=math.log(e[0] + floor)), 0.0)
        sd = float(rise.std())
        out[b] = (rise - rise.mean()) / sd if sd > 1e-9 else 0.0
    return out


def _coarse(v: np.ndarray, m: np.ndarray) -> tuple[float, float, float]:
    """Best shift of the clip's onsets `v` along the mic's `m`: (offset seconds, score, lead)."""
    nv, nm = v.shape[1], m.shape[1]
    size = 1 << (nv + nm - 1).bit_length()
    corr = np.zeros(size, np.float64)
    for b in range(v.shape[0]):
        corr += np.fft.irfft(np.conj(np.fft.rfft(v[b], size)) * np.fft.rfft(m[b], size), size)
    lags = np.concatenate([np.arange(0, nm), np.arange(-(nv - 1), 0)])  # frames, in corr's own order
    vals = np.concatenate([corr[:nm], corr[size - (nv - 1) :]]) if nv > 1 else corr[:nm]
    sd = float(vals.std())
    if sd < 1e-12 or len(vals) < 8:
        return 0.0, 0.0, 0.0
    k = int(np.argmax(vals))
    peak = float(vals[k])
    z = (peak - float(vals.mean())) / sd
    chance = math.sqrt(2.0 * math.log(len(vals)))
    away = np.abs(lags - lags[k]) > 100  # more than 1 s from the best
    second = float(vals[away].max()) if away.any() else 0.0
    lead = peak / second if second > 1e-12 else 99.0
    # Between two 10 ms steps: a parabola through the peak and its neighbours.
    lag = float(lags[k])
    by_lag = {
        int(lags[j]): float(vals[j])
        for j in (k - 1, k + 1)
        if 0 <= j < len(vals) and abs(int(lags[j]) - int(lags[k])) == 1
    }
    lo, hi = by_lag.get(int(lags[k]) - 1), by_lag.get(int(lags[k]) + 1)
    if lo is not None and hi is not None and (lo - 2 * peak + hi) < 0:
        lag += 0.5 * (lo - hi) / (lo - 2 * peak + hi)
    return lag * HOP / SR, z / chance, min(lead, 99.0)


def _fine(xv: np.ndarray, xm: np.ndarray, offset: float, a: float, b: float) -> float | None:
    """The offset to the sample, from the waveforms of clip seconds [a, b]. None if they do not agree."""
    w = int(FINE_WINDOW_S * SR)
    i0, i1 = int(a * SR), int(b * SR)
    j0 = i0 + int(round(offset * SR)) - w
    seg_v = xv[i0:i1]
    seg_m = xm[max(j0, 0) : max(j0 + (i1 - i0) + 2 * w, 0)]
    if j0 < 0:
        seg_m = np.concatenate([np.zeros(-j0, np.float32), seg_m])
    if len(seg_v) < SR or len(seg_m) < len(seg_v):
        return None
    size = 1 << (len(seg_m) + len(seg_v)).bit_length()
    fv, fm = np.fft.rfft(seg_v, size), np.fft.rfft(seg_m, size)
    cross = np.conj(fv) * fm
    freqs = np.fft.rfftfreq(size, 1 / SR)
    weight = ((freqs >= 200) & (freqs <= 4000)) / np.maximum(np.abs(cross), 1e-12)  # phase only, voice band
    r = np.fft.irfft(cross * weight, size)[: 2 * w + 1]
    k = int(np.argmax(r))
    rest = np.delete(r, range(max(0, k - 8), min(len(r), k + 9)))
    if len(rest) == 0 or r[k] < float(rest.mean()) + 6.0 * float(rest.std()):
        return None
    lag = float(k)
    if 0 < k < len(r) - 1 and (r[k - 1] - 2 * r[k] + r[k + 1]) < 0:
        lag += 0.5 * (r[k - 1] - r[k + 1]) / (r[k - 1] - 2 * r[k] + r[k + 1])
    return (j0 + lag - i0) / SR


def _fine_points(xv: np.ndarray, xm: np.ndarray, offset: float, a: float, b: float) -> list[tuple[float, float]]:
    """(clip time, exact offset there) for up to FINE_SEGMENTS short stretches spread over the
    overlap [a, b]. Short, because two recorders' clocks drift apart: over a long stretch the
    waveforms stop lining up at any single shift. Stretches where they do not agree are left out."""
    length = min(FINE_SEGMENT_S, b - a)
    if length < 1.0:
        return []
    count = int(min(FINE_SEGMENTS, max(1, (b - a) // length)))
    starts = [a + (b - a - length) * i / max(count - 1, 1) for i in range(count)] if count > 1 else [a]
    points = []
    for t0 in starts:
        exact = _fine(xv, xm, offset, t0, t0 + length)
        if exact is not None:
            points.append((t0 + length / 2, exact))
    return points


def sync(xv: np.ndarray, xm: np.ndarray, ov: np.ndarray | None = None, om: np.ndarray | None = None) -> Sync:
    """Line a clip's camera audio `xv` up with a mic recording `xm` (both 16 kHz mono floats)."""
    ov = onsets(xv) if ov is None else ov
    om = onsets(xm) if om is None else om
    offset, score, lead = _coarse(ov, om)
    dur_v, dur_m = len(xv) / SR, len(xm) / SR
    a, b = max(0.0, -offset), min(dur_v, dur_m - offset)
    result = Sync(
        offset=round(offset, 4),
        score=round(score, 2),
        lead=round(lead, 2),
        overlap=round(max(0.0, b - a), 2),
        fine=False,
    )
    if result.overlap < MIN_OVERLAP_S or score < WEAK_SCORE or lead < MIN_LEAD:
        return result
    points = _fine_points(xv, xm, offset, a, b)
    if points:
        result.fine = True
        times, offs = np.array([p[0] for p in points]), np.array([p[1] for p in points])
        result.offset = round(float(np.median(offs)), 5)
        if len(points) >= 3 and times[-1] - times[0] >= DRIFT_MIN_S:
            slope, at_zero = np.polyfit(times, offs, 1)
            if float(np.abs(offs - (slope * times + at_zero)).max()) < 0.002:  # the stretches agree on one line
                result.drift_ppm = round(float(slope) * 1e6, 1)
                result.offset = round(float(slope * (a + b) / 2 + at_zero), 5)  # exact in the middle of the overlap
    return result


# ------------------------------------------------------------------------------- files


def find_mics(project) -> list[Path]:
    """Audio files in the project's footage folders (not in derived-media or music folders)."""
    music = [Path(d).expanduser().resolve() for d in project.workspace.settings.music_dirs]
    found: list[Path] = []
    for root in project.footage:
        root_path = Path(root).expanduser()
        if root_path.is_file():
            candidates = [root_path] if root_path.suffix.lower() in AUDIO_EXTENSIONS else []
        else:
            candidates = []
            for dirpath, dirnames, filenames in os.walk(root_path):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d.lower() not in SKIP_DIR_NAMES)
                candidates += [
                    Path(dirpath, n)
                    for n in sorted(filenames)
                    if not n.startswith(".") and os.path.splitext(n)[1].lower() in AUDIO_EXTENSIONS
                ]
        for c in candidates:
            c = c.resolve()
            if c not in found and not any(m == c or m in c.parents for m in music):
                found.append(c)
    return found


def mics_for(project) -> list[Path]:
    """find_mics, looked up once per run (the folders are walked once, not once per clip)."""
    if "_mics" not in project.__dict__:
        project.__dict__["_mics"] = find_mics(project)
    return project.__dict__["_mics"]


def cache_names(project) -> set[str]:
    """The cache folders that hold this project's mic audio (so `clean` knows they are in use)."""
    names = set()
    for m in find_mics(project):
        try:
            names.add(f"mic-{mic_key(m)}")
        except OSError:
            pass
    return names


def mic_key(path: Path) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]


def _mic_audio(project, path: Path) -> tuple[np.ndarray, np.ndarray] | None:
    """The mic file as 16 kHz mono and its onsets, cached. None if it cannot be read."""
    d = project.workspace.cache_dir / f"mic-{mic_key(path)}"
    wav, npy = d / "audio16k.wav", d / "onsets.npy"
    try:
        if not wav.is_file():
            log.info("  reading mic audio %s", path.name)
            media.extract_audio(path, wav)
        x = audio_mod.read_wav(wav)
        if npy.is_file():
            on = np.load(npy)
        else:
            on = onsets(x)
            tmp = d / f"onsets.{os.getpid()}.part.npy"
            np.save(tmp, on)
            tmp.replace(npy)
        return x, on
    except (RuntimeError, ValueError, OSError, wave.Error) as e:
        log.warning(
            "skipping mic audio %s: %s", path.name, str(e).splitlines()[0][:160] if str(e) else type(e).__name__
        )
        return None


# ------------------------------------------------------------------------------- one clip


@dataclass
class Link:
    """What was found for one clip. `mic` is "" when no audio file matched."""

    mic: str = ""
    offset: float = 0.0
    score: float = 0.0
    lead: float = 0.0
    overlap: float = 0.0
    fine: bool = False
    drift_ppm: float | None = None
    confidence: str = "no match"
    covers: float = 0.0  # share of the clip the mic recording covers
    snr_camera: float | None = None
    snr_mic: float | None = None
    transcribe_from: str = "camera"
    why: str = ""

    @property
    def name(self) -> str:
        return Path(self.mic).name if self.mic else ""


def snr(feat: audio_mod.AudioFeatures) -> float:
    """How far speech stands above the background, in dB: the voice-band level while someone is
    talking against the level in the quietest tenth of the recording."""
    if feat.n < 50:
        return 0.0
    return round(float(feat.speech_level()) - float(np.percentile(feat.voice_db, 10)), 1)


def _write_wav(path: Path, x: np.ndarray) -> None:
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.part.wav")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(x, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())
    tmp.replace(path)


def aligned(xm: np.ndarray, offset: float, samples: int) -> np.ndarray:
    """The mic recording on the clip's clock: `samples` long, silent where the mic was not recording."""
    out = np.zeros(samples, np.float32)
    start = int(round(offset * SR))
    a, b = max(start, 0), min(start + samples, len(xm))
    if b > a:
        out[a - start : b - start] = xm[a:b]
    return out


def link_source(
    project, src, feat: audio_mod.AudioFeatures, force: bool = False, mics: list[Path] | None = None
) -> Link:
    """Find the audio file recorded with this clip, line it up, and decide which of the two to
    transcribe from. Cached until the set of audio files changes."""
    from .analyze import SourceCache

    cache = SourceCache(project, src)
    meta = cache.p("mic.json")
    mics = mics_for(project) if mics is None else mics
    if not project.workspace.settings.mic_sync:
        mics = []
    signature = {"version": MIC_VERSION, "mics": sorted(mic_key(m) for m in mics)}
    if meta.is_file() and not force:
        try:
            saved = json.loads(meta.read_text())
            if saved.get("signature") == signature:
                link = Link(**saved["link"])
                if not link.mic or link.transcribe_from != "mic" or cache.p("mic16k.wav").is_file():
                    return link
        except (ValueError, TypeError, KeyError):
            pass
    link = Link()
    cam_wav = cache.p("audio16k.wav")
    if mics and src.info.has_audio and cam_wav.is_file():
        xv = audio_mod.read_wav(cam_wav)
        ov = onsets(xv)
        best: tuple[Sync, Path, np.ndarray] | None = None
        for m in mics:
            got = _mic_audio(project, m)
            if got is None:
                continue
            s = sync(xv, got[0], ov, got[1])
            if s.ok and (best is None or s.score > best[0].score):
                best = (s, m, got[0])
        if best is None:
            link.why = "no audio file matches this clip's sound"
        else:
            s, m, xm = best
            link = Link(
                mic=str(m),
                offset=s.offset,
                score=s.score,
                lead=s.lead,
                overlap=s.overlap,
                fine=s.fine,
                drift_ppm=s.drift_ppm,
                confidence=s.confidence,
                covers=round(float(s.overlap) / max(len(xv) / SR, 1e-6), 3),
            )
            wav = cache.p("mic16k.wav")
            _write_wav(wav, aligned(xm, s.offset, len(xv)))
            mic_feat = audio_mod.analyze_wav(wav)
            audio_mod.save(mic_feat, cache.p("mic.npz"))
            link.snr_camera, link.snr_mic = snr(feat), snr(mic_feat)
            if link.covers < 0.98:
                link.why = f"the mic covers only {link.covers:.0%} of the clip"
            elif link.snr_mic < link.snr_camera:
                link.why = f"the camera's audio is cleaner (speech {link.snr_camera:.0f} dB above background, mic {link.snr_mic:.0f} dB)"
            else:
                link.transcribe_from = "mic"
                link.why = (
                    f"speech {link.snr_mic:.0f} dB above background on the mic, {link.snr_camera:.0f} dB on the camera"
                )
    elif mics and not src.info.has_audio:
        link.why = "the clip has no audio to line a mic up with"
    cachefile.write_json(meta, {"signature": signature, "link": asdict(link)})
    return link


def load_link(project, src) -> Link:
    from .analyze import SourceCache

    try:
        return Link(**json.loads(SourceCache(project, src).p("mic.json").read_text())["link"])
    except (OSError, ValueError, TypeError, KeyError):
        return Link()


def transcription_audio(project, src, feat: audio_mod.AudioFeatures, link: Link):
    """(wav to transcribe, its features, "camera" | "mic:<file>")."""
    from .analyze import SourceCache

    cache = SourceCache(project, src)
    if link.transcribe_from == "mic" and cache.p("mic16k.wav").is_file() and cache.p("mic.npz").is_file():
        return cache.p("mic16k.wav"), audio_mod.load(cache.p("mic.npz")), f"mic:{link.name}@{link.offset:.3f}"
    return cache.p("audio16k.wav"), feat, "camera"


# ------------------------------------------------------------------------------- the timeline


@dataclass
class MicUse:
    """What a timeline needs to play the mic's recording under one clip, with the camera muted."""

    file: Path
    info: Any  # the audio file's MediaInfo
    offset: float  # mic time = clip time + offset, exact at clip time `mid`
    drift_ppm: float = 0.0  # how much faster the mic's clock runs than the camera's
    mid: float = 0.0
    lufs: float | None = None  # loudness of the talking as the mic heard it
    peak: float | None = None  # true peak of the stretch of the file this clip covers

    def at(self, t: float) -> float:
        """The time in the audio file that is heard at clip time `t`."""
        return t + self.offset + self.drift_ppm * 1e-6 * (t - self.mid)

    def covers(self, t0: float, t1: float) -> bool:
        """Is the audio file recording all the way through this stretch of the clip? With a little
        to spare at its end: a cut is moved to a frame after this is asked."""
        return self.at(t0) >= 0.0 and self.at(t1) <= float(self.info.duration) - 0.1


def _levels(project, src, link: Link, analysis, path: Path) -> tuple[float | None, float | None]:
    """(speech loudness, true peak) of the mic under this clip. Measured once and kept: the peak
    reads the audio file."""
    from . import loudness

    folder = project.workspace.cache_dir / src.key
    meta = folder / "mic_levels.json"
    signature = {"mic": mic_key(path), "offset": link.offset, "version": MIC_VERSION}
    saved = cachefile.read_json(meta)
    if isinstance(saved, dict) and saved.get("for") == signature:
        return saved.get("lufs"), saved.get("peak")
    lufs = None
    wav = folder / "mic16k.wav"
    if wav.is_file():
        regions = loudness.speech_regions([(w.start, w.end) for w in analysis.words], analysis.speech)
        lufs = loudness.speech_lufs(audio_mod.read_wav(wav), SR, regions)
    peak = media.true_peak(path, start=link.offset, duration=float(src.info.duration))
    if folder.is_dir():
        cachefile.write_json(meta, {"for": signature, "lufs": lufs, "peak": peak})
    return lufs, peak


def _audio_file(project, path: Path) -> tuple[Any, float]:
    """(the audio file's MediaInfo or None if it cannot be read, its recorder's start time). Read
    once a run: one long recording usually serves many clips."""
    seen = project.__dict__.setdefault("_mic_files", {})
    if path not in seen:
        try:
            seen[path] = (media.probe(path), media.recorder_start(path))
        except Exception:
            seen[path] = (None, 0.0)
    return seen[path]


def timeline_use(project, src, analysis) -> tuple[MicUse | None, str, str]:
    """(how to play the mic under this clip, the audio file's name, why not).

    The mic is put in the timeline where it was the one transcribed (it covers the clip and its
    speech is the cleaner), someone talks in the clip, and the audio file has no start time of its
    own. With (None, name, why) the camera's sound stays, as before; ("", "") when no audio file
    was lined up with the clip at all. Reads only; makes no folder."""
    try:
        link = Link(**json.loads((project.workspace.cache_dir / src.key / "mic.json").read_text())["link"])
    except (OSError, ValueError, TypeError, KeyError):
        return None, "", ""
    if not link.mic:
        return None, "", ""
    path = Path(link.mic)
    if not project.workspace.settings.mic_in_timeline:
        return None, path.name, "`mic_in_timeline` is off in roughcut.toml"
    if link.transcribe_from != "mic":
        return None, path.name, link.why or "the camera's audio was the one transcribed"
    if not analysis.words:
        return (
            None,
            path.name,
            "nobody talks in this clip, and for everything else the camera's own sound is the better one",
        )
    if not path.is_file():
        return None, path.name, "the audio file is not there now"
    info, start = _audio_file(project, path)
    if info is None:  # an audio file that can no longer be read is a reason, not a failed build
        return None, path.name, "the audio file cannot be read"
    if start or info.timecode:
        clock = f"{start / 3600:.1f} h" if start else info.timecode
        return (
            None,
            path.name,
            f"it carries a start time of its own ({clock}, a recorder's clock). Resolve places such a file by "
            "that time, and what it then does with our timeline has not been seen in an import",
        )
    a = max(0.0, -link.offset)
    lufs, peak = _levels(project, src, link, analysis, path)
    use = MicUse(path, info, link.offset, link.drift_ppm or 0.0, a + link.overlap / 2, lufs, peak)
    return use, path.name, ""


# ------------------------------------------------------------------------------- the project


def describe(link: Link) -> str:
    """One line for footage.md and `roughcut mics`."""
    if not link.mic:
        return ""
    where = (
        f"clip starts {link.offset:.3f} s into it"
        if link.offset >= 0
        else f"it starts {-link.offset:.3f} s into the clip"
    )
    text = f"mic {link.name}: {where}, confidence {link.confidence}"
    if not link.fine:
        text += " (to about 5 ms)"
    if link.drift_ppm is not None and abs(link.drift_ppm) * link.overlap / 1e6 > 0.008:
        text += f", clocks drift {abs(link.drift_ppm) * link.overlap / 1e3:.0f} ms over the clip"
    return text + f" · transcribed from the {link.transcribe_from}" + (f" ({link.why})" if link.why else "")


def report(project) -> list[str]:
    """Every audio file and what it lined up with."""
    mics = mics_for(project)
    if not mics:
        return []
    from .analyze import SourceCache

    links = [(src, load_link(project, src)) for src in project.sources]
    looked = any(SourceCache(project, src).p("mic.json").is_file() for src in project.sources)
    out = [
        "| audio file | clip | clip starts at (in the audio file) | confidence | transcribed from |",
        "|---|---|---|---|---|",
    ]
    for m in mics:
        rows = [(src, ln) for src, ln in links if ln.mic == str(m)]
        if not rows and not looked:
            out.append(f"| {m.name} | | | not lined up yet: nothing has been transcribed | |")
        elif not rows:
            out.append(f"| {m.name} | none | | no clip matches it | |")
        for src, ln in rows:
            out.append(
                f"| {m.name} | {src.id} {src.name} | {ln.offset:.3f} s | {ln.confidence} "
                f"({ln.score:.1f}× chance) | {ln.transcribe_from} |"
            )
    return out
