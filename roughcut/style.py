"""Learn a style from vlogs you love.

`roughcut style add <youtube url or file>` downloads a 720p copy (yt-dlp, for
analysis only; it stays in your workspace and is never used in an edit) and measures:

- every shot length (camera cuts), teaser pacing, black beats;
- punch-ins: consecutive shots of the same framing at a different scale;
- loudness, how much of the video has someone talking, how much of the rest has music/sound;
- contact sheets of the opening and the whole video, so Claude can read typography,
  captions, transitions and graphics by eye and write them into `notes.md`.

`roughcut style build` merges all references into `taste/profile.json`: a weighted
median of every metric, used as targets by `roughcut build`'s style check.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import numpy as np

from . import audio as audio_mod
from . import cachefile, media
from . import shots as shots_mod
from .config import Workspace
from .fonts import load_font
from .metrics import METRICS, ShotList, longest_quiet, pace_metrics, shot_metrics
from .safety import own_folder

log = logging.getLogger("roughcut")

NOTES_TEMPLATE = """# {title}
{url}

Filled in by Claude from the contact sheets (`sheets/`) and metrics. Keep each line concrete
enough to copy: font look, size, position, colour, timing, frequency.

## Structure
- opening / teaser:
- title card:
- chapters / day changes:
- ending:

## Pacing & cutting
- talking:
- b-roll:
- transitions (and how often):

## Text on screen
- captions (style, size, position, case, how often):
- place / time labels:
- reaction text, stickers, memes:

## Sound
- music (bed under talking? level? changes?):
- sound effects (what, when):

## Colour & look
-

## Steal this
- the 3 things that make this channel feel like itself:
"""


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or "ref"


def _new_ref_dir(ws: Workspace, title: str, url: str) -> Path:
    """The folder for a reference: named after its title, plus a few characters of its address when
    that name says nothing (a title in Japanese has no a-z0-9 in it) or belongs to another video."""
    slug = slugify(title)
    old = cachefile.read_json(refs_dir(ws) / slug / "meta.json")
    taken = isinstance(old, dict) and old.get("url") != url
    if slug == "ref" or taken:
        slug += "-" + hashlib.sha1(url.encode()).hexdigest()[:6]
    return own_folder(refs_dir(ws) / slug)


def refs_dir(ws: Workspace) -> Path:
    d = ws.taste_dir / "refs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ref_dir(ws: Workspace, slug: str) -> Path:
    """The folder of an existing reference, by the slug `style list` shows."""
    d = refs_dir(ws) / slug
    if slug not in {p.name for p in refs_dir(ws).iterdir()} or d.is_symlink() or not (d / "meta.json").is_file():
        raise ValueError(f"no reference {slug!r}; `roughcut style list` shows them")
    return d


def add_reference(ws: Workspace, source: str, name: str | None = None, weight: float = 1.0) -> Path:
    is_url = re.match(r"^https?://", source) is not None
    if is_url:
        info = _ytdlp_info(source)
        title = info.get("title") or source
        channel = info.get("channel") or info.get("uploader") or ""
        d = _new_ref_dir(ws, name or (f"{channel}-{title}" if channel else title), source)
        if _kept_without_video(d):
            # Measured, and its video deleted to save space. Only captions can still be missing:
            # fetch those, and read the talking again from them and the sound that was kept.
            _ytdlp_captions(source, d)
            data = json.loads((d / "metrics.json").read_text())
            data["metrics"].update(_speech_metrics(d))
            data["speech_version"] = SPEECH_VERSION
            (d / "metrics.json").write_text(json.dumps(data, indent=1))
            return d
        video = _ytdlp_download(source, d)
        meta = {
            "name": name or title,
            "title": title,
            "channel": channel,
            "url": source,
            "duration": info.get("duration"),
            "weight": weight,
        }
    else:
        src = Path(source).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"{src} is not there. Give a YouTube link or the path of a video file.")
        d = _new_ref_dir(ws, name or src.stem, str(src))
        video = src
        meta = {"name": name or src.stem, "title": src.stem, "channel": "", "url": str(src), "weight": weight}
    meta["video"] = str(video)
    (d / "meta.json").write_text(json.dumps(meta, indent=1))
    analyze_reference(d)
    notes = d / "notes.md"
    if not notes.exists():
        notes.write_text(NOTES_TEMPLATE.format(title=meta["title"], url=meta["url"]))
    return d


def _kept_without_video(d: Path) -> bool:
    """A reference that was measured and whose video file is gone: its measurements, sheets, notes
    and sound are what the style is built from, so it is not downloaded again."""
    data = cachefile.read_json(d / "metrics.json")
    measured = isinstance(data, dict) and isinstance(data.get("metrics"), dict)
    has_video = any(p.suffix in _VIDEO_TYPES for p in d.glob("video.*"))
    return measured and not has_video and (d / "audio16k.wav").is_file()


# What `python -m yt_dlp` does, without the current folder on the import path: a json.py lying in the
# workspace would be run in place of Python's own.
_YTDLP_MODULE = "import sys; sys.path[:] = [p for p in sys.path if p]; import yt_dlp; yt_dlp.main()"


def _ytdlp() -> list[str]:
    """yt-dlp from RoughCut's own environment if it is there (it was installed for this, and is
    usually newer than one left on PATH), otherwise the one on PATH."""
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-c", _YTDLP_MODULE]
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    raise RuntimeError(
        "yt-dlp is needed to analyse YouTube links: `brew install yt-dlp` or `pip install yt-dlp`. "
        "You can also pass a downloaded video file instead of a link."
    )


def _ytdlp_info(url: str) -> dict:
    proc = subprocess.run(
        [*_ytdlp(), "--dump-single-json", "--no-playlist", "--skip-download", url],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp could not read {url}: {proc.stderr.strip()[-400:]}")
    return json.loads(proc.stdout)


_VIDEO_TYPES = (".mp4", ".mkv", ".webm", ".mov")


def _ytdlp_download(url: str, d: Path) -> Path:
    vids = [p for p in sorted(d.glob("video.*")) if p.suffix in _VIDEO_TYPES]
    if not vids:
        media.run(
            [
                *_ytdlp(),
                "--no-playlist",
                "-f",
                "bv*[height<=720]+ba/b[height<=720]/b",
                "--merge-output-format",
                "mp4",
                "-o",
                "video.%(ext)s",  # relative: yt-dlp would also expand a %(...)s in the folder part
                url,
            ],
            cwd=d,
        )
        vids = [p for p in sorted(d.glob("video.*")) if p.suffix in _VIDEO_TYPES]
        if not vids:
            raise RuntimeError("yt-dlp finished but no video file was written")
    _ytdlp_captions(url, d)
    return vids[0]


def _ytdlp_captions(url: str, d: Path) -> None:
    """The video's English captions, if it has any. They are asked for after the video and on their
    own: YouTube often refuses caption requests ("429 Too Many Requests") while serving the video,
    and a reference without captions can still be measured, from its sound."""
    if any(d.glob("*.vtt")):
        return
    try:
        media.run(
            [
                *_ytdlp(),
                "--no-playlist",
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                # Named one by one: a pattern like "en.*" also asks for every machine translation
                # into English, dozens of requests for files nobody reads.
                "--sub-langs",
                "en,en-orig,en-US,en-GB",
                "--sub-format",
                "vtt",
                "--sleep-subtitles",
                "1",
                "-o",
                "video.%(ext)s",
                url,
            ],
            cwd=d,
        )
    except RuntimeError as e:
        reason = (str(e).strip().splitlines() or ["no reason given"])[-1][:200]
        log.warning(
            "could not fetch the captions (%s). Talking is measured from the sound instead, which also "
            "counts singing and loud music; run the same `roughcut style add` again later to fetch them.",
            reason,
        )


# ------------------------------------------------------------------ analysis


def analyze_reference(d: Path) -> dict:
    meta = json.loads((d / "meta.json").read_text())
    video = Path(meta["video"])
    info = media.probe(video)
    log.info("  measuring shots in %s", video.name)
    stats = shots_mod.decode_stats(video, info.fps, max_fps=30.0)
    cuts = shots_mod.detect_cuts(stats)
    shot_list = shots_mod.shots_from(stats, cuts, info.duration)
    blacks = _black_beats(stats)
    log.info("  checking %d cuts for punch-ins", len(cuts))
    punches = _punch_ins(video, shot_list)
    picture = [s for s in shot_list if s.luma >= 14]  # black beats are counted separately
    m: dict[str, float | None] = {}
    m.update(
        shot_metrics(
            ShotList(
                [s.duration for s in picture],
                [s.start for s in picture],
                [p for p, _ in punches if p > 1.0],
                len(blacks),
                info.duration,
            )
        )
    )
    if punches:  # a punch-out (0.87x) is the same zoom step seen from the other side
        m["punch.scale"] = round(statistics.median(max(p, 1 / p) for p, _ in punches), 3)

    # Audio: loudness, speech share, music bed.
    if info.has_audio:
        m["audio.integrated_lufs"] = _lufs(video)  # None when ffmpeg gives no reading
        m.update(_speech_metrics(d, video))
    result = {
        "speech_version": SPEECH_VERSION,
        "pace_version": PACE_VERSION,
        "metrics": m,
        "shots": [s.to_list() for s in shot_list],
        "punch_ins": [[round(t, 2), round(sc, 3)] for sc, t in punches],
        "black_beats": blacks,
        "duration": info.duration,
    }
    (d / "metrics.json").write_text(json.dumps(result, indent=1))
    _sheets(video, shot_list, d / "sheets")
    return result


def _black_beats(stats: shots_mod.PictureStats, min_s: float = 0.25) -> list[list[float]]:
    dark = stats.luma < 14
    out = []
    i = 0
    n = len(dark)
    while i < n:
        if dark[i]:
            j = i
            while j < n and dark[j]:
                j += 1
            if (j - i) / stats.fps >= min_s and i > 0 and j < n:
                out.append([round(i / stats.fps, 2), round(j / stats.fps, 2)])
            i = j
        else:
            i += 1
    return out


def _punch_ins(video: Path, shot_list) -> list[tuple[float, float]]:
    """(scale, time) for consecutive shots that show the same framing at a different scale."""
    try:
        import cv2
    except ImportError:
        log.warning("opencv not installed; skipping punch-in detection")
        return []
    out = []
    orb = cv2.ORB.create(800)
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    pairs = []
    for a, b in zip(shot_list, shot_list[1:]):
        if a.duration < 0.3 or b.duration < 0.3:
            continue
        pairs.append((b.start, max(a.start, b.start - 0.08), b.start + 0.08))
    for t, ta, tb in pairs:
        fa, fb = media.grab_frames(video, [ta, tb], 480)
        ga = cv2.cvtColor(np.array(fa), cv2.COLOR_RGB2GRAY)
        gb = cv2.cvtColor(np.array(fb), cv2.COLOR_RGB2GRAY)
        ka, da = orb.detectAndCompute(ga, None)
        kb, db = orb.detectAndCompute(gb, None)
        if da is None or db is None or len(ka) < 30 or len(kb) < 30:
            continue
        matches = matcher.match(da, db)
        if len(matches) < 30:
            continue
        src = np.array([ka[m.queryIdx].pt for m in matches], dtype=np.float32)
        dst = np.array([kb[m.trainIdx].pt for m in matches], dtype=np.float32)
        M, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0)
        if M is None or inliers is None:
            continue
        n_in = int(inliers.sum())
        if n_in < 25 or n_in / len(matches) < 0.35:
            continue
        scale = float(np.hypot(M[0, 0], M[1, 0]))
        if 1.05 <= scale <= 1.9 or 0.5 <= scale <= 0.95:
            out.append((scale, t))
    return out


def _lufs(video: Path) -> float | None:
    proc = subprocess.run(
        ["ffmpeg", "-nostats", "-i", str(video), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    m = re.findall(r"I:\s+(-?\d+(?:\.\d+)?) LUFS", proc.stderr)
    return float(m[-1]) if m else None


# How the talking share is measured. Raised when the method changes, so that references measured
# before are read again from the files already in their folder (no download, no video decoding).
SPEECH_VERSION = 3  # 3: the longest stretch without talking, from captions


def _speech_metrics(d: Path, video: Path | None = None) -> dict[str, float]:
    """How much of a reference has someone talking, and how much of the rest has sound or music."""
    wav = d / "audio16k.wav"
    if not wav.is_file():
        if video is None:
            return {}
        media.extract_audio(video, wav)
    feat = audio_mod.analyze_wav(wav)
    speech_mask = feat.vad.copy()
    subs = _subtitle_spans(d)
    if subs:
        speech_mask = np.zeros_like(feat.vad)
        for s, e in subs:
            speech_mask[feat.idx(s) : feat.idx(e) + 1] = True
    out = {"speech.share": round(100 * float(speech_mask.mean()), 1) if len(speech_mask) else 0.0}
    if subs:
        # Only from captions. Measured from the sound, singing and music count as talking, and the
        # longest quiet stretch (usually a music sequence) is exactly what would be missed.
        out["speech.longest_quiet"] = round(longest_quiet(subs, feat.duration)[0], 1)
    quiet = ~speech_mask
    if quiet.any():
        level = feat.speech_level() - 20
        out["audio.music_bed"] = round(100 * float((feat.total_db[quiet] > level).mean()), 1)
    return out


PACE_VERSION = 1


def refresh_pace(d: Path) -> bool:
    """Give a reference measured before opening and body pace existed those two numbers, from the
    shots already stored with it. True if it changed."""
    f = d / "metrics.json"
    data = cachefile.read_json(f)
    if not isinstance(data, dict) or data.get("pace_version") == PACE_VERSION:
        return False
    shots, total = data.get("shots"), data.get("duration")
    if not isinstance(data.get("metrics"), dict) or not isinstance(shots, list) or not isinstance(total, (int, float)):
        return False
    try:
        picture = [shots_mod.Shot.from_list(s) for s in shots]
    except (TypeError, ValueError, IndexError):
        return False
    data["metrics"].update(pace_metrics([s.start for s in picture if s.luma >= 14 and s.duration > 0], float(total)))
    data["pace_version"] = PACE_VERSION
    f.write_text(json.dumps(data, indent=1))
    return True


def refresh_speech(d: Path) -> bool:
    """Measure a reference's talking again if it was measured by an older method. True if it changed."""
    f = d / "metrics.json"
    data = cachefile.read_json(f)
    if not isinstance(data, dict) or data.get("speech_version") == SPEECH_VERSION:
        return False
    if not isinstance(data.get("metrics"), dict) or not (d / "audio16k.wav").is_file():
        return False
    log.info("  measuring the talking in %s again", d.name)
    data["metrics"].update(_speech_metrics(d))
    data["speech_version"] = SPEECH_VERSION
    f.write_text(json.dumps(data, indent=1))
    return True


def _subtitle_spans(d: Path) -> list[tuple[float, float]]:
    vtts = sorted(d.glob("*.vtt"))
    return subtitle_spans(vtts[0].read_text(errors="replace")) if vtts else []


_CUE = re.compile(r"(?:(\d+):)?(\d+):(\d+\.\d+)\s+-->\s+(?:(\d+):)?(\d+):(\d+\.\d+)")
_WORD_TIME = re.compile(r"<(?:(\d+):)?(\d+):(\d+\.\d+)>")
_TAG = re.compile(r"<[^>]*>")
# "[Music]", "(laughs)", "♪ la la ♪", ">>": what a caption file writes where nobody is talking.
_NOT_WORDS = re.compile(r"\[[^\]]*\]|\([^)]*\)|♪[^♪]*♪|[♪>]")


def _secs(h: str | None, m: str, s: str) -> float:
    return (int(h) if h else 0) * 3600 + int(m) * 60 + float(s)


def subtitle_spans(text: str) -> list[tuple[float, float]]:
    """Where someone is talking, according to a caption file (WebVTT).

    Captions somebody wrote: each cue is on screen for the line it holds. YouTube's automatic
    captions are different: a line stays up until the next one replaces it, through any silence, so
    the cue times say "always talking". Those files carry a time for every word instead, and the
    talking is read from the words. Sound notes ("[Music]") are not talking in either kind."""
    cues: list[tuple[float, float, list[str]]] = []
    open_cue = False  # a cue's text runs from its time line to the next empty line
    for line in text.splitlines():
        m = _CUE.match(line.strip())
        if m:
            cues.append((_secs(m[1], m[2], m[3]), _secs(m[4], m[5], m[6]), []))
            open_cue = True
        elif not line:
            open_cue = False
        elif open_cue:
            cues[-1][2].append(line)  # a line holding one space is part of the text: see below
    spans: list[tuple[float, float]] = []
    if any(_WORD_TIME.search(x) for _s, _e, lines in cues for x in lines):
        # Two lines to a cue: the line before (or a space), then the words being said now. Between
        # them sits a cue a hundredth of a second long that only holds the finished line.
        words: list[tuple[float, str]] = []
        for start, end, lines in cues:
            if end - start < 0.05 or not lines:
                continue
            new, t, pos = lines[-1], start, 0
            for m in _WORD_TIME.finditer(new):
                words.append((t, new[pos : m.start()]))
                t, pos = _secs(m[1], m[2], m[3]), m.end()
            words.append((t, new[pos:]))
        said = [(t, _NOT_WORDS.sub("", _TAG.sub("", w)).strip()) for t, w in sorted(words)]
        for (t, w), nxt in zip(said, [*said[1:], (float("inf"), "")]):
            if w:  # a word lasts until the next one starts, and never longer than a slow word does
                spans.append((t, min(nxt[0], t + 0.25 + 0.06 * len(w))))
    else:
        for start, end, lines in cues:
            if end > start and _NOT_WORDS.sub("", _TAG.sub("", " ".join(lines))).strip():
                spans.append((start, end))
    merged: list[tuple[float, float]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1] + 0.3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _sheets(video: Path, shot_list, out: Path, cols: int = 6, rows: int = 5, tw: int = 320) -> list[Path]:
    """Opening: one frame per shot for the first 90 s (teaser pacing, title cards).
    Then one frame every 6 s for the rest, to catch captions, labels and graphics."""
    from PIL import Image, ImageDraw

    own_folder(out)
    for old in out.glob("*.jpg"):
        old.unlink()
    opening = [round(s.start + min(0.4, s.duration / 2), 2) for s in shot_list if s.start < 90]
    end = shot_list[-1].end if shot_list else 0
    rest = [round(t, 2) for t in np.arange(90, end, 6.0)]
    font = load_font(None, 15)
    paths = []
    for name, times in (("opening", opening), ("body", rest)):
        per = cols * rows
        for k in range(0, len(times), per):
            chunk = times[k : k + per]
            thumbs = media.grab_frames(video, chunk, tw)
            th = max(t.height for t in thumbs)
            sheet = Image.new(
                "RGB", (cols * (tw + 4) + 4, ((len(chunk) + cols - 1) // cols) * (th + 4) + 4), (15, 15, 15)
            )
            dr = ImageDraw.Draw(sheet)
            for j, (t, im) in enumerate(zip(chunk, thumbs)):
                x, y = 4 + (j % cols) * (tw + 4), 4 + (j // cols) * (th + 4)
                sheet.paste(im, (x, y))
                lab = f"{int(t // 60)}:{t % 60:04.1f}"
                dr.rectangle([x, y, x + 10 + 8 * len(lab), y + 19], fill=(0, 0, 0))
                dr.text((x + 4, y + 1), lab, fill=(255, 220, 0), font=font)
            p = out / f"{name}_{k // per + 1:02d}.jpg"
            sheet.save(p, quality=80)
            paths.append(p)
    return paths


# ------------------------------------------------------------------ profile


def list_refs(ws: Workspace) -> list[dict]:
    refs = []
    for d in sorted(refs_dir(ws).iterdir()):
        if not (d / "meta.json").is_file():
            continue
        refresh_speech(d)
        refresh_pace(d)
        meta = json.loads((d / "meta.json").read_text())
        metrics = json.loads((d / "metrics.json").read_text())["metrics"] if (d / "metrics.json").is_file() else {}
        notes = (d / "notes.md").read_text() if (d / "notes.md").is_file() else ""
        filled = notes.strip() != NOTES_TEMPLATE.format(title=meta.get("title", ""), url=meta.get("url", "")).strip()
        refs.append(
            {
                "slug": d.name,
                "dir": d,
                "meta": meta,
                "metrics": metrics,
                "notes_filled": filled,
                "captions": bool(_subtitle_spans(d)),
            }
        )
    return refs


NEEDS_CAPTIONS = ("speech.share",)  # wrong when read from the sound of a video with music


def build_profile(ws: Workspace) -> dict:
    """Weighted median of each metric across references -> taste/profile.json."""
    refs = list_refs(ws)
    if not refs:
        raise RuntimeError("No style references yet. Add some with `roughcut style add <youtube link>`.")
    targets: dict[str, float] = {}
    spread: dict[str, list[float]] = {}
    left_out: dict[str, list[str]] = {}
    some_captions = any(r["captions"] for r in refs)
    for key in METRICS:
        # A reference without captions has its talking read from the sound, where music and singing
        # count as talking. Where others have captions, it stays out of that one number.
        by_sound = [r for r in refs if key in NEEDS_CAPTIONS and some_captions and not r["captions"]]
        vals = [
            (r["metrics"][key], float(r["meta"].get("weight", 1.0)))
            for r in refs
            if isinstance(r["metrics"].get(key), (int, float)) and r not in by_sound
        ]
        if by_sound:
            left_out[key] = [r["slug"] for r in by_sound]
        if not vals:
            continue
        targets[key] = round(_weighted_median(vals), 3)
        spread[key] = [round(min(v for v, _ in vals), 3), round(max(v for v, _ in vals), 3)]
    profile = {
        "references": [
            {
                "slug": r["slug"],
                "name": r["meta"].get("name"),
                "weight": r["meta"].get("weight", 1.0),
                "notes": str((r["dir"] / "notes.md").relative_to(ws.root)),
            }
            for r in refs
        ],
        "targets": targets,
        "range": spread,
        "left_out": left_out,
    }
    (ws.taste_dir / "profile.json").write_text(json.dumps(profile, indent=1))
    return profile


def _weighted_median(vals: list[tuple[float, float]]) -> float:
    vals = sorted(vals)
    total = sum(w for _, w in vals)
    acc = 0.0
    for v, w in vals:
        acc += w
        if acc >= total / 2:
            return v
    return statistics.median(v for v, _ in vals)
