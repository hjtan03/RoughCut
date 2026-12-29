"""Per-source analysis, cached by file identity so it only ever runs once per file.

Cache layout (workspace/.cache/<source key>/):
    audio16k.wav     mono analysis audio
    audio.npz        10 ms voice/total energy + VAD
    transcript.json  words with timestamps + confidence
    proxy.mp4        small H.264 proxy (sheets, previews, fast seeking)
    picture.npz      per-frame luma / motion / histogram distance
    quality.npz      sharpness / exposure / global motion at 15 fps (b-roll scoring)
    analysis.json    summary: shots, speech, loud events, parameters used
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import audio as audio_mod
from . import cachefile, loudness, media
from . import quality as quality_mod
from . import shots as shots_mod
from . import transcribe as tr
from .config import Settings
from .project import Project, Source
from .shots import Shot

log = logging.getLogger("roughcut")

ANALYSIS_VERSION = 4


# A steady voiced stretch and a word may share this much (word times are loose) and still be two things.
HUM_WORD_OVERLAP = 0.05


@dataclass
class Analysis:
    duration: float
    transcript: tr.Transcript = field(default_factory=tr.Transcript)
    speech: list[tuple[float, float]] = field(default_factory=list)  # VAD speech runs
    loud: list[tuple[float, float, float]] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    speech_level: float = -30.0
    hums: list[tuple[float, float, float]] = field(default_factory=list)  # steady voiced stretches (start, end, Hz)
    speech_lufs: float | None = None  # BS.1770 integrated loudness of the talking; None = no speech to measure
    true_peak: float | None = None  # dBTP of the whole clip's audio; None = unknown or silent
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def words(self) -> list[tr.Word]:
        return self.transcript.words

    @property
    def speech_ratio(self) -> float:
        if self.duration <= 0:
            return 0.0
        covered = 0.0
        last_end = -1.0
        for w in self.words:
            s, e = max(w.start, last_end), w.end
            if e > s:
                covered += e - s
            last_end = max(last_end, w.end)
        return covered / self.duration

    @property
    def cut_times(self) -> list[float]:
        return [s.start for s in self.shots[1:]]

    def shot_at(self, t: float) -> Shot | None:
        for s in self.shots:
            if s.start <= t < s.end:
                return s
        return self.shots[-1] if self.shots and t >= self.shots[-1].end else None

    def words_in(self, a: float, b: float) -> list[tr.Word]:
        return [w for w in self.words if w.end > a and w.start < b]

    def words_under_hum(self, hs: float, he: float, fillers: set[str]) -> list[tr.Word]:
        """The ordinary (non-filler) words a steady voiced stretch lies under."""
        return [
            w
            for w in self.words
            if min(he, w.end) - max(hs, w.start) > HUM_WORD_OVERLAP and tr.normalize(w.text) not in fillers
        ]

    def free_hums(self, fillers: set[str]) -> list[tuple[float, float]]:
        """Steady voiced stretches no word accounts for: "ummm"s the recogniser left out. Not the
        ones under an ordinary word (that is its vowel), and not the ones under or right next to a
        transcribed "um" (that is the um, already a word). The one test for what footage.md marks
        `~ filler?` and what the build cuts."""
        free = []
        for hs, he, _hz in self.hums:
            if self.words_under_hum(hs, he, fillers):
                continue
            said = any(
                min(he, w.end + 0.3) - max(hs, w.start - 0.3) > HUM_WORD_OVERLAP and tr.normalize(w.text) in fillers
                for w in self.words
            )
            if not said:
                free.append((hs, he))
        return free

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": ANALYSIS_VERSION,
            "duration": self.duration,
            "speech": self.speech,
            "loud": self.loud,
            "shots": [s.to_list() for s in self.shots],
            "speech_level": self.speech_level,
            "hums": self.hums,
            "speech_lufs": self.speech_lufs,
            "true_peak": self.true_peak,
            "params": self.params,
        }


class SourceCache:
    def __init__(self, project: Project, src: Source):
        self.src = src
        self.dir = project.cache_dir(src)

    def p(self, name: str) -> Path:
        return self.dir / name

    @property
    def proxy(self) -> Path | None:
        p = self.p("proxy.mp4")
        return p if p.is_file() else None


ERROR_FILE = "ingest_error.txt"


def one_line(exc: BaseException, limit: int = 160) -> str:
    """The useful last line of an error (ffmpeg puts the reason at the end of a long stderr dump)."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    text = lines[-1] if lines else type(exc).__name__
    return text if len(text) <= limit else text[: limit - 1] + "…"


def record_error(project: Project, src: Source, reason: str | None) -> None:
    """Remember why a source could not be analysed (None clears it)."""
    f = SourceCache(project, src).p(ERROR_FILE)
    if reason is None:
        f.unlink(missing_ok=True)
    else:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(reason + "\n")


def analysis_error(project: Project, src: Source) -> str | None:
    """Why the last ingest skipped this source, if it did."""
    f = SourceCache(project, src).p(ERROR_FILE)
    return f.read_text().strip() if f.is_file() else None


def _transcript_params(s: Settings, src: Source | None = None) -> dict[str, Any]:
    """What a cached transcript depends on. For sidecar transcripts that includes the sidecar file
    itself (size and modified time, or None when there is none): one added or edited after the
    first ingest must be read on the next."""
    params: dict[str, Any] = {
        "transcriber": tr.pick_backend(s),
        "model": s.whisper_model,
        "lang": s.whisper_language,
        "disfluency": s.keep_disfluencies,
    }
    if src is not None and params["transcriber"] == "sidecar":
        try:
            st = tr.sidecar_path(Path(src.path)).stat()
            params["sidecar"] = [st.st_size, st.st_mtime_ns]
        except OSError:
            params["sidecar"] = None
    return params


# Seconds of work per stage in this process, for the summary `roughcut ingest` prints. Picture
# stages run on two threads beside transcription, so the stages can add up to more than the wall time.
STAGE_SECONDS: dict[str, float] = {}
_stage_lock = threading.Lock()


@contextmanager
def timed(stage: str) -> Iterator[None]:
    t0 = time.perf_counter()
    try:
        yield
    finally:
        with _stage_lock:
            STAGE_SECONDS[stage] = STAGE_SECONDS.get(stage, 0.0) + time.perf_counter() - t0


def _old_meta(cache: SourceCache, force: bool) -> dict[str, Any]:
    old = cachefile.read_json(cache.p("analysis.json")) if not force else None
    return old if isinstance(old, dict) and old.get("version") == ANALYSIS_VERSION else {}


def stage_audio(project: Project, src: Source, force: bool = False) -> audio_mod.AudioFeatures:
    cache = SourceCache(project, src)
    if not src.info.has_audio:
        return audio_mod.silent_features(src.info.duration)
    wav = cache.p("audio16k.wav")
    if not wav.is_file() or force:
        log.info("  %s: extracting audio", src.id)
        with timed("audio"):
            media.extract_audio(Path(src.path), wav)
    npz = cache.p("audio.npz")
    if npz.is_file() and not force:
        try:
            return audio_mod.load(npz)
        except cachefile.DAMAGED:
            log.info("  %s: audio analysis in the cache is damaged, making it again", src.id)
    with timed("audio"):
        feat = audio_mod.analyze_wav(wav)
        audio_mod.save(feat, npz)
    return feat


def stage_transcript(
    project: Project,
    src: Source,
    feat: audio_mod.AudioFeatures,
    old_params: dict[str, Any],
    force: bool = False,
    transcribe: bool = True,
) -> tuple[tr.Transcript, dict[str, Any] | None]:
    """Returns the transcript and the params to record (None = nothing new computed)."""
    from . import micsync

    s = project.workspace.settings
    cache = SourceCache(project, src)
    tjson = cache.p("transcript.json")
    if not src.info.has_audio or not transcribe or s.transcriber == "none":
        # Nothing will be transcribed, and the transcript is all a separate mic is used for so far:
        # do not read and line up every audio file in the footage folder for nothing.
        cached = _read_transcript(tjson) if not force else None
        return (cached[0], None) if cached else (tr.Transcript(), None)
    want = _transcript_params(s, src)
    # An external mic's recording of this clip, if there is one and it is the cleaner of the two.
    link = micsync.link_source(project, src, feat, force)
    wav, feat, heard = micsync.transcription_audio(project, src, feat, link)
    if heard != "camera":
        want["audio"] = heard  # a different source (or a different offset) is a different transcript
    vad_speech = audio_mod.intervals(feat.vad, min_len_s=0.2, merge_gap_s=0.3)
    speech_seconds = sum(e - b for b, e in vad_speech)
    cached = _read_transcript(tjson) if not force else None
    if cached:
        transcript, made_with = cached
        recorded = old_params.get("transcript") == want
        # What the transcript says it was made with decides. analysis.json only speaks for transcripts
        # written before they carried that: it can be a run behind (see below), and then it would
        # vouch for a transcript made with other settings by a run that stopped half way.
        if made_with == want if made_with is not None else recorded:
            if transcript.refit < tr.REFIT_VERSION:
                # Transcribed before word times were re-fitted to the audio: do that now, no re-transcription.
                _refit(src, transcript, feat)
                cachefile.write_json(tjson, {**transcript.to_dict(), "params": want})
            # Not recorded: transcribed by a run that stopped before the clip was finished (Ctrl-C, or a
            # later stage failed), so analysis.json never noted it. Keep it; this is the most expensive stage.
            return transcript, (None if recorded else want)
    if want["transcriber"] == "sidecar" and not tr.sidecar_path(Path(src.path)).is_file():
        transcript = tr.Transcript(backend="sidecar")
    elif speech_seconds < 0.5 and want["transcriber"] != "sidecar":
        transcript = tr.Transcript(backend="skipped-no-speech")
    else:
        log.info("  %s: transcribing %.0f s of speech (%s)", src.id, speech_seconds, want["transcriber"])
        if heard != "camera":
            log.info("  %s: using %s", src.id, micsync.describe(link))
        with timed("transcription"):
            transcript = tr.clean(tr.transcribe(wav, Path(src.path), s), vad_speech)
    _refit(src, transcript, feat)
    # The transcript carries what it was made with, so it stands on its own if this run stops here.
    cachefile.write_json(tjson, {**transcript.to_dict(), "params": want})
    return transcript, want


def _refit(src: Source, transcript: tr.Transcript, feat: audio_mod.AudioFeatures) -> None:
    for w, start, end in tr.refit_words(transcript, feat):
        log.info(
            '  %s: "%s" %.2f–%.2f s held %.1f s of silence; now %.2f–%.2f s',
            src.id,
            w.text,
            start,
            end,
            (end - start) - (w.end - w.start),
            w.start,
            w.end,
        )


def _proxy_height(cache: SourceCache) -> int | None:
    """The height the cached proxy was made at, or None if that was never recorded (a proxy from
    before this was tracked: it is not made again on a guess, that is the slowest picture step)."""
    try:
        return int(json.loads(cache.p("proxy.json").read_text())["height"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _note_proxy_height(cache: SourceCache, height: int) -> None:
    note = cache.p("proxy.json")
    tmp = note.with_suffix(".part")
    tmp.write_text(json.dumps({"height": height}))
    tmp.replace(note)


def _read_transcript(tjson: Path) -> tuple[tr.Transcript, dict[str, Any] | None] | None:
    """(transcript, the params it was made with if recorded), or None if missing or damaged."""
    d = cachefile.read_json(tjson)
    if not isinstance(d, dict):
        return None
    try:
        return tr.Transcript.from_dict(d), d.get("params")
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def stage_picture(
    project: Project, src: Source, old: dict[str, Any], force: bool = False, proxy: bool = True
) -> tuple[list[Shot], dict[str, Any] | None]:
    s = project.workspace.settings
    cache = SourceCache(project, src)
    info = src.info
    if not info.has_video:
        return [Shot(0.0, info.duration, 0.0, 0.0)], None
    if proxy and (cache.proxy is None or force or _proxy_height(cache) not in (None, s.proxy_height)):
        log.info("  %s: making %dp proxy", src.id, s.proxy_height)
        with timed("proxies"):
            media.make_proxy(Path(src.path), cache.p("proxy.mp4"), s.proxy_height, s.video_encoder)
        _note_proxy_height(cache, s.proxy_height)
    elif proxy and cache.proxy is not None and _proxy_height(cache) is None:
        # A proxy from before the height was recorded. Assume it was made with today's setting, so a
        # later change of the setting is noticed.
        _note_proxy_height(cache, s.proxy_height)
    # "rate" and "grid": cuts found with another frame rate, or before frames were resampled onto
    # the clip's own grid, are found again.
    pic_params = {"cut_threshold": s.cut_threshold, "rate": info.rate, "grid": "fps"}
    pnpz = cache.p("picture.npz")
    if pnpz.is_file() and not force and old.get("params", {}).get("picture") == pic_params and old.get("shots"):
        return [Shot.from_list(v) for v in old["shots"]], None
    if pnpz.is_file() and not force:
        # Found by a run that stopped before the clip was finished (Ctrl-C while a later clip was
        # being transcribed): analysis.json never recorded them. Keep them.
        kept = cachefile.read_json(cache.p("shots.json"))
        if isinstance(kept, dict) and kept.get("params") == pic_params and kept.get("shots"):
            try:
                return [Shot.from_list(v) for v in kept["shots"]], pic_params
            except (TypeError, ValueError, IndexError):
                pass
    log.info("  %s: finding camera cuts", src.id)
    decode_from = cache.proxy or Path(src.path)
    with timed("camera cuts"):
        shots, stats = shots_mod.analyze_picture(decode_from, info.fps, info.duration, s.cut_threshold)
    shots_mod.save_stats(stats, pnpz)
    # The shots stand on their own from here, whatever happens to the rest of this run.
    cachefile.write_json(cache.p("shots.json"), {"params": pic_params, "shots": [sh.to_list() for sh in shots]})
    return shots, pic_params


def measure_hums(project: Project, src: Source, feat: audio_mod.AudioFeatures) -> list[tuple[float, float, float]]:
    """Steady voiced stretches in a source ("ummm"), from its cached analysis audio."""
    wav = SourceCache(project, src).p("audio16k.wav")
    if not src.info.has_audio or not wav.is_file():
        return []
    return audio_mod.find_hums(audio_mod.read_wav(wav), feat)


def measure_speech_lufs(
    project: Project, src: Source, transcript: tr.Transcript, vad_speech: list[tuple[float, float]]
) -> float | None:
    """Loudness of the talking in a source, from its cached analysis audio. None if nobody talks
    (or the audio is gone from the cache)."""
    wav = SourceCache(project, src).p("audio16k.wav")
    if not src.info.has_audio or not wav.is_file():
        return None
    regions = loudness.speech_regions(transcript.spans, vad_speech)
    return loudness.speech_lufs(audio_mod.read_wav(wav), audio_mod.SAMPLE_RATE, regions)


def measure_true_peak(src: Source) -> float | None:
    return media.true_peak(Path(src.path)) if src.info.has_audio else None


def finalize(
    project: Project,
    src: Source,
    feat: audio_mod.AudioFeatures,
    transcript: tr.Transcript,
    shots: list[Shot],
    params: dict[str, Any],
) -> Analysis:
    speech = audio_mod.intervals(feat.vad, min_len_s=0.2, merge_gap_s=0.3)
    # Shots kept from an earlier run may reach past a length that has since been read more exactly.
    end = src.info.duration
    shots = [replace(s, end=min(s.end, end)) for s in shots if s.start < end] or shots
    analysis = Analysis(
        duration=src.info.duration,
        transcript=transcript,
        speech=speech,
        loud=audio_mod.loud_events(feat, transcript.spans) if src.info.has_audio else [],
        shots=shots,
        speech_level=round(feat.speech_level(), 1),
        hums=measure_hums(project, src, feat),
        speech_lufs=measure_speech_lufs(project, src, transcript, speech),
        true_peak=measure_true_peak(src),
        params=params,
    )
    cachefile.write_json(SourceCache(project, src).p("analysis.json"), analysis.to_dict())
    return analysis


def up_to_date(project: Project, src: Source, old: dict[str, Any]) -> bool:
    """True when the clip's analysis.json already says everything finalize() would work out again:
    it has every measurement, it is for the clip's current length, and nothing it was put together
    from (audio, transcript, shots) has been written since. Then a re-run has nothing to do for this
    clip, and must not read its audio three more times to find that out."""
    if not old or any(k not in old for k in ("hums", "speech_lufs", "true_peak")):
        return False
    if abs(float(old.get("duration", -1.0)) - src.info.duration) > 1e-6:
        return False
    cache = SourceCache(project, src)
    try:
        done = cache.p("analysis.json").stat().st_mtime_ns
    except OSError:
        return False
    parts = [cache.p(n) for n in ("audio16k.wav", "audio.npz", "transcript.json", "shots.json", "picture.npz")]
    return all(p.stat().st_mtime_ns <= done for p in parts if p.is_file())


def ingest_source(
    project: Project, src: Source, *, force: bool = False, transcribe: bool = True, proxy: bool = True
) -> Analysis:
    """All stages for one source, in order (see pipeline.ingest for the parallel version)."""
    old = _old_meta(SourceCache(project, src), force)
    params = dict(old.get("params", {}))
    feat = stage_audio(project, src, force)
    transcript, tp = stage_transcript(project, src, feat, params, force, transcribe)
    shots, pp = stage_picture(project, src, old, force, proxy)
    if tp is not None:
        params["transcript"] = tp
    if pp is not None:
        params["picture"] = pp
    return finalize(project, src, feat, transcript, shots, params)


def load_analysis(project: Project, src: Source) -> Analysis:
    if src.changed:
        raise FileNotFoundError(
            f"{src.id} ({src.name}) was replaced on disk after it was analysed. "
            f"Run `roughcut ingest {project.name}` to analyse the new file."
        )
    cache = SourceCache(project, src)
    meta = cache.p("analysis.json")
    if not meta.is_file():
        raise FileNotFoundError(
            f"{src.id} ({src.name}) has not been analysed yet. Run `roughcut ingest {project.name}`."
        )
    d = cachefile.read_json(meta)
    if not isinstance(d, dict):
        raise FileNotFoundError(
            f"{src.id} ({src.name}): its analysis in the cache is damaged. Run `roughcut ingest {project.name}`."
        )
    if d.get("version") != ANALYSIS_VERSION:
        raise FileNotFoundError(f"{src.id}: analysis is from an older RoughCut. Run `roughcut ingest {project.name}`.")
    tjson = cache.p("transcript.json")
    cached = _read_transcript(tjson)
    transcript = cached[0] if cached else tr.Transcript()
    speech = [tuple(x) for x in d.get("speech", [])]
    if "speech_lufs" not in d:
        # Analysed before loudness was measured: add it now from the cached audio (no re-ingest needed).
        d["speech_lufs"] = measure_speech_lufs(project, src, transcript, speech)
        cachefile.write_json(meta, d)
    if "true_peak" not in d:
        d["true_peak"] = measure_true_peak(src)
        cachefile.write_json(meta, d)
    if "hums" not in d:
        # Analysed before steady voiced stretches were looked for: add them from the cached audio.
        d["hums"] = measure_hums(project, src, load_audio(project, src))
        cachefile.write_json(meta, d)
    return Analysis(
        duration=d["duration"],
        transcript=transcript,
        speech=speech,
        loud=[tuple(x) for x in d.get("loud", [])],
        shots=[Shot.from_list(v) for v in d.get("shots", [])],
        speech_level=d.get("speech_level", -30.0),
        hums=[tuple(x) for x in d.get("hums", [])],
        speech_lufs=d.get("speech_lufs"),
        true_peak=d.get("true_peak"),
        params=d.get("params", {}),
    )


def load_quality(project: Project, src: Source, force: bool = False) -> quality_mod.Quality:
    """Per-frame picture quality for a source, measured once and cached (see quality.py). Empty when
    the file has no picture or cannot be decoded: scoring is an extra, never a reason to stop."""
    cache = SourceCache(project, src)
    f = cache.p("quality.npz")
    q = None if force else (quality_mod.load(f) if f.is_file() else None)
    video = cache.proxy or Path(src.path)
    # Sharpness depends on the size of the picture it is measured on, so scores from a 540p proxy and
    # from a 360p one (or from the original) cannot be ranked against each other. Remember which
    # picture was measured and measure again when that is no longer the one in use.
    height = _proxy_height(cache) if cache.proxy else None
    basis = "original" if not cache.proxy else (f"proxy {height}" if height else "")
    if q is not None and not q.basis and basis:
        q.basis = basis  # measured before this was recorded: taken to be today's picture
        quality_mod.save(q, f)
    if q is not None and (q.basis == basis or not basis):
        return q
    if not src.info.has_video or not video.is_file():
        return quality_mod.empty()
    try:
        log.info("  %s: scoring picture quality", src.id)
        q = quality_mod.measure(video)
        q.basis = basis
    except (RuntimeError, OSError) as e:
        log.warning("  %s: picture quality not measured (%s)", src.id, str(e).strip().splitlines()[-1][:120])
        return quality_mod.empty()
    f.parent.mkdir(parents=True, exist_ok=True)
    quality_mod.save(q, f)
    return q


def load_audio(project: Project, src: Source) -> audio_mod.AudioFeatures:
    npz = SourceCache(project, src).p("audio.npz")
    if npz.is_file():
        try:
            return audio_mod.load(npz)
        except cachefile.DAMAGED:
            raise FileNotFoundError(
                f"{src.id} ({src.name}): its audio analysis in the cache is damaged. "
                f"Run `roughcut ingest {project.name}`."
            ) from None
    return audio_mod.silent_features(src.info.duration)
