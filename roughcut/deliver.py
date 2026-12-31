"""Everything written next to the FCPXML: captions (.srt), YouTube chapters,
a low-res preview of the edit, and a reel of everything that was left out."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from . import frames
from .analyze import SourceCache
from .build import Black, Piece, Timeline, mic_in
from .media import concat_line, h264_args, run
from .project import Source
from .timebase import fmt_seconds, frames_to_timecode

log = logging.getLogger("roughcut")


# ---------------------------------------------------------------- captions / chapters


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(tl: Timeline, path: Path, case: str | None = None) -> Path | None:
    if not tl.captions:
        return None
    out = []
    for i, c in enumerate(tl.captions, start=1):
        text = c.text.lower() if case == "lower" else c.text
        out += [str(i), f"{_srt_time(c.start)} --> {_srt_time(c.end)}", text, ""]
    path.write_text("\n".join(out), encoding="utf-8")
    return path


# Resolve leaves the markers of an FCPXML out, and reads them from an EDL instead (right-click the
# timeline in the Media Pool > Timelines > Import > Timeline Markers from EDL). One event per marker:
#
#     001 001 V C 00:00:17:49 00:00:17:50 00:00:17:49 00:00:17:50
#     the note |C:ResolveColorBlue |M:the name |D:1
#
# The layout is the one Resolve writes itself and that another project imported into 21.2 (cuefold,
# docs/resolve-compatibility.md [R9b]). The record timecodes are the timeline's own, so they count
# from the timeline's start: 00:00:00:00 for a timeline imported from our FCPXML into Resolve 21.
EDL_COLOURS = {"review": "Red", "warning": "Yellow", "note": "Blue"}
EDL_NAMES = {"review": "REVIEW", "warning": "check", "note": "note"}
_EDL_ORDER = ("review", "warning", "note")


def _edl_text(text: str) -> str:
    """One line, and no "|": that character separates the fields of the marker line."""
    return " ".join(text.replace("|", "/").split())


def marker_edl(tl: Timeline) -> str | None:
    """The timeline's notes as a marker EDL for Resolve, or None when there are none.

    A timeline holds one marker a frame, so notes that share a frame become one marker with both
    texts. Non-drop timecode at the timeline's rate, as the FCPXML declares the timeline."""
    if not tl.markers:
        return None
    last = max(0, tl.total_frames - 1)
    at: dict[int, list] = {}
    for mk in tl.markers:
        at.setdefault(min(max(0, mk.tl_frame), last), []).append(mk)
    lines = [f"TITLE: {_edl_text(tl.title) or 'RoughCut'}", "FCM: NON-DROP FRAME", ""]
    for n, frame in enumerate(sorted(at), 1):
        group = at[frame]
        kind = next((k for k in _EDL_ORDER if any(m.kind == k for m in group)), "note")
        start, end = frames_to_timecode(frame, tl.rate), frames_to_timecode(frame + 1, tl.rate)
        note = " · ".join(dict.fromkeys(_edl_text(m.note) for m in group))
        lines += [
            f"{n:03d} 001 V C {start} {end} {start} {end}",
            f"{note} |C:ResolveColor{EDL_COLOURS[kind]} |M:{EDL_NAMES[kind]} |D:1",
            "",
        ]
    return "\r\n".join(lines) + "\r\n"


def write_marker_edl(tl: Timeline, path: Path) -> Path | None:
    text = marker_edl(tl)
    if text is None:
        return None
    path.write_bytes(text.encode("utf-8"))  # bytes: the line ends are CRLF on every system
    return path


def write_chapters(tl: Timeline, path: Path) -> Path | None:
    """YouTube chapters from labels marked "chapter": true. YouTube needs 0:00 first and >= 10 s apart."""
    chapters = sorted((ov.tl_start / float(tl.rate), ov.text) for ov in tl.overlays if ov.chapter)
    if not chapters:
        return None
    if chapters[0][0] < 10:
        chapters[0] = (0.0, chapters[0][1])  # the first chapter takes the 0:00 slot
    else:
        chapters.insert(0, (0.0, "intro"))
    merged: list[tuple[float, str]] = []
    for t, text in chapters:
        if merged and t - merged[-1][0] < 10:
            continue
        merged.append((0.0 if not merged else t, text))
    lines = [f"{_yt(t)} {text}" for t, text in merged]
    if len(merged) < 3:
        lines.append("# YouTube shows chapters only when there are at least 3 of them.")
    path.write_text("\n".join(lines) + "\n")
    return path


def _yt(t: float) -> str:
    t = int(t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------- preview

SEG_VERSION = 4
PCM = ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]


def _workers(project) -> int:
    """How many pieces to render at once: `render_workers` in roughcut.toml, or by default half the
    cores (each ffmpeg is itself threaded), at least 2 and at most 8."""
    want = int(getattr(project.workspace.settings, "render_workers", 0) or 0)
    return want if want > 0 else max(2, min(8, (os.cpu_count() or 4) // 2))


def _piece_encoder(encoder: str) -> str:
    """The encoder for the preview and the reel. Left on "auto", that is x264 in software: the
    picture is small (540p and under), which software spreads over every core, while a hardware
    encoder takes one frame after another. (Measured: 150 clips in 78 s against 196 s; the labels
    of a 5:50 preview in 2.6 s against 13.1 s.) A specific `video_encoder` in roughcut.toml is
    respected."""
    return "libx264" if encoder == "auto" else encoder


def _ffmpeg_job(cmd: list[str]) -> Callable[[Path], None]:
    """A job that runs `cmd` with the output file appended."""

    def job(out: Path) -> None:
        run([*cmd, str(out)])

    return job


def render_segments(jobs: dict[Path, Callable[[Path], None]], workers: int) -> None:
    """Make the missing cache pieces, several at a time. Each is written under a temporary name and
    renamed when complete, so a stopped build never leaves half a piece that the next build would
    take for finished. The first failure stops the rest and is raised."""
    if not jobs:
        return

    def one(item: tuple[Path, Callable[[Path], None]]) -> None:
        final, make = item
        tmp = final.with_name(f".{final.stem}.{os.getpid()}.part{final.suffix}")
        try:
            make(tmp)
            os.replace(tmp, final)
        finally:
            tmp.unlink(missing_ok=True)

    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        for _ in pool.map(one, jobs.items()):
            pass
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _segment_key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, default=str).encode()).hexdigest()[:16]


def _media_stamp(path: Path) -> tuple[str, int, int]:
    """The file a segment is rendered from, for its cache key: path, size and modified time. The
    path alone is not enough: a source replaced on disk, or a proxy made again at another size,
    keeps its path, and the old segments would be served for the new picture."""
    try:
        st = path.stat()
        return (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return (str(path), -1, -1)


def render_preview(project, tl: Timeline, out: Path, height: int = 540, encoder: str = "auto") -> Path:
    """Low-res render of the whole edit, including punch-ins, volume changes, black beats and labels.
    Segments are cached by content, so after a small plan change only the changed pieces re-render."""
    rate = f"{tl.rate.numerator}/{tl.rate.denominator}"
    width = int(round(height * tl.width / tl.height / 2) * 2)
    seg_dir = project.workspace.cache_dir / "preview_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    segs: list[Path] = []
    jobs: dict[Path, Callable[[Path], None]] = {}  # pieces not in the cache yet
    fade = 0.02  # 20 ms audio fades so preview cuts don't click
    for el in tl.elements:
        secs = el.tl_dur / float(tl.rate)
        if isinstance(el, Black):
            key = _segment_key("black", el.tl_dur, rate, width, height, SEG_VERSION)
            f = seg_dir / f"{key}.mov"
            if not f.is_file():
                jobs[f] = _ffmpeg_job(
                    [
                        "ffmpeg",
                        "-y",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=black:s={width}x{height}:r={rate}",
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=r=48000:cl=stereo",
                        "-vf",
                        f"trim=end_frame={el.tl_dur}",
                        "-af",
                        f"atrim=0:{secs:.6f}",
                        *h264_args(_piece_encoder(encoder), 26),
                        *PCM,
                        "-dn",
                    ]
                )
            segs.append(f)
            continue
        pc: Piece = el
        cache = SourceCache(project, pc.src)
        src = cache.proxy or Path(pc.src.path)
        seek = pc.src_in
        blur = pc.frame is not None and pc.frame.kind == "blur"
        if blur and pc.rendered is not None:  # the clip the timeline uses: show exactly that
            src, seek, blur = pc.rendered, pc.rendered_in / float(tl.rate), False
        # Old keys stay as they were (the cache of every earlier build still fits); only the new look adds to them.
        look: list[Any] = ["blurred sides"] if blur else []
        mic_at = None
        if pc.mic is not None:  # the piece sounds like the timeline: the mic's recording, from the same spot
            mic_at = float(mic_in(pc, tl.rate))
            look += ["mic", *_media_stamp(pc.mic.file), mic_at]
        key = _segment_key(
            "piece", _media_stamp(src), seek, el.tl_dur, pc.scale, pc.volume_db, rate, width, height, SEG_VERSION, *look
        )
        f = seg_dir / f"{key}.mov"
        if not f.is_file():
            vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
            )
            if pc.scale > 1.0001:
                sw, sh = int(width * pc.scale) // 2 * 2, int(height * pc.scale) // 2 * 2
                vf += f",scale={sw}:{sh},crop={width}:{height}"
            elif pc.scale < 0.9999:  # small on black
                sw, sh = max(2, int(width * pc.scale) // 2 * 2), max(2, int(height * pc.scale) // 2 * 2)
                vf += f",scale={sw}:{sh},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
            vf += f",fps={rate},setpts=PTS-STARTPTS,trim=end_frame={el.tl_dur}"
            if blur:  # blurred sides, when the clip itself has not been rendered (a preview on its own)
                vf = frames.blur_filter(width, height, tl.rate, el.tl_dur).removeprefix("[0:v]").removesuffix("[v]")
            vol = "" if pc.volume_db is None else f"volume={pc.volume_db}dB,"
            # Audio exactly as long as the video (apad + atrim), with 20 ms fades so cuts don't click.
            af = (
                f"asetpts=PTS-STARTPTS,{vol}aresample=48000,afade=t=in:st=0:d={fade},"
                f"afade=t=out:st={max(0.0, secs - fade):.4f}:d={fade},apad,atrim=0:{secs:.6f}"
            )
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{seek:.4f}", "-i", str(src)]
            if mic_at is not None:
                cmd += ["-ss", f"{mic_at:.4f}", "-i", str(pc.mic.file), "-map", "0:v:0", "-map", "1:a:0", "-af", af]
            elif pc.src.info.has_audio:
                cmd += ["-map", "0:v:0", "-map", "0:a:0", "-af", af]
            else:
                cmd += [
                    "-f",
                    "lavfi",
                    "-i",
                    "anullsrc=r=48000:cl=stereo",
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-af",
                    f"atrim=0:{secs:.6f}",
                ]
            cmd += ["-vf", vf, *h264_args(_piece_encoder(encoder), 26), *PCM, "-dn", "-map_metadata", "-1"]
            jobs[f] = _ffmpeg_job(cmd)
        segs.append(f)
    render_segments(jobs, _workers(project))

    with tempfile.TemporaryDirectory(prefix="roughcut_preview_") as tmp:
        lst = Path(tmp) / "list.txt"
        lst.write_text("\n".join(concat_line(p) for p in segs))
        base = Path(tmp) / "base.mov"
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(base)])
        out.parent.mkdir(parents=True, exist_ok=True)
        _composite(tl, base, out, width, height, encoder)
    return out


def _composite(tl: Timeline, base: Path, out: Path, width: int, height: int, encoder: str) -> None:
    """Burn labels (their real animated ProRes clips) and music into the preview.
    Each label input is time-shifted to its slot (-itsoffset) so it is only decoded while on screen;
    labels go in batches so a long vlog doesn't build one enormous filter graph."""
    # Bars and outlines first: a label over them is drawn on top, as in Resolve.
    on_top: list[Any] = [*tl.frames, *tl.overlays]
    overlays = [ov for ov in on_top if ov.file is not None]
    rate = float(tl.rate)
    batch = 24
    with tempfile.TemporaryDirectory(prefix="roughcut_comp_") as tmp:
        current = base
        for k in range(0, len(overlays), batch):
            chunk = overlays[k : k + batch]
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(current)]
            filters, last = [], "[0:v]"
            for j, ov in enumerate(chunk, start=1):
                # One thread each: left alone, every label's decoder starts one per core and holds that many
                # full-size frames, 3 GB for 16 labels of which one is on screen.
                cmd += ["-threads", "1", "-itsoffset", f"{ov.tl_start / rate:.4f}", "-i", str(ov.file)]
                filters.append(f"[{j}:v]scale={width}:{height},format=yuva420p[o{j}]")
                filters.append(f"{last}[o{j}]overlay=0:0:eof_action=pass:format=auto[v{j}]")
                last = f"[v{j}]"
            nxt = Path(tmp) / f"pass{k // batch}.mov"
            cmd += [
                "-filter_complex",
                ";".join(filters),
                "-map",
                last,
                "-map",
                "0:a",
                *h264_args(_piece_encoder(encoder), 22),
                "-c:a",
                "copy",
                str(nxt),
            ]
            run(cmd)
            current = nxt
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(current)]
        # Music and voiceover: (file, where in it, how long, level, where in the edit).
        extra = [(mu.file, mu.file_in, mu.tl_dur / rate, mu.gain_db, mu.tl_start / rate) for mu in tl.music]
        extra += preview_voice(tl)
        if extra:
            filters = []
            inputs = ["[0:a]"]
            for j, (file, file_in, d, gain, t0) in enumerate(extra, start=1):
                cmd += ["-ss", f"{file_in:.3f}", "-i", str(file)]
                filters.append(
                    f"[{j}:a]atrim=0:{d:.3f},volume={gain}dB,aresample=48000,"
                    f"aformat=channel_layouts=stereo,adelay={int(round(t0 * 1000))}:all=1[m{j}]"
                )
                inputs.append(f"[m{j}]")
            filters.append("".join(inputs) + f"amix=inputs={len(inputs)}:duration=first:normalize=0[aout]")
            cmd += ["-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[aout]"]
        cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
        run(cmd)


def preview_voice(tl: Timeline) -> list[tuple[Path, float, float, float, float]]:
    """What is heard of the voiceover in the preview: the recording of each line that has one, and
    the scratch reading of each line that was given one. (The Resolve timeline never gets the
    scratch reading: fcpxml.py goes by `VoiceCue.file` alone.)"""
    rate = float(tl.rate)
    out = []
    for cue in tl.voice:
        slot = cue.tl_dur / rate
        if cue.file is not None:
            out.append((cue.file, cue.file_in, slot, cue.gain_db, cue.tl_start / rate))
        elif cue.scratch is not None:
            out.append((cue.scratch, 0.0, slot, 0.0, cue.tl_start / rate))
    return out


# ---------------------------------------------------------------- cut reel


def unusable_sources(project) -> list[tuple[Source, str]]:
    """Clips that can be in neither the edit nor the left-out reel, each with the reason: the file
    is gone, ingest could not read it, or it was replaced on disk and not analysed since (what is
    known about it describes the old file)."""
    from .analyze import analysis_error

    out = []
    for src in project.sources:
        if src.missing:
            out.append((src, "the file was moved or deleted"))
        elif analysis_error(project, src):
            out.append((src, f"could not be analysed ({analysis_error(project, src)})"))
        elif src.changed:
            out.append((src, f"replaced on disk since it was analysed; run `roughcut ingest {project.name}`"))
    return out


def unused_ranges(project, tl: Timeline, min_len: float = 1.0) -> list[tuple[Source, float, float]]:
    """Source stretches that are not in the edit (excluding tiny pause trims). Clips that cannot be
    read are not offered: see `unusable_sources`."""
    out = []
    used: dict[str, list[tuple[float, float]]] = {}
    for pc in tl.pieces:
        used.setdefault(pc.clip, []).append((pc.src_in, pc.src_out))
    skip = {src.id for src, _why in unusable_sources(project)}
    for src in project.sources:
        if src.id in skip:
            continue
        spans = sorted(used.get(src.id, []))
        cur = 0.0
        for a, b in spans + [(src.info.duration, src.info.duration)]:
            if a - cur >= min_len:
                out.append((src, cur, a))
            cur = max(cur, b)
    return out


def _text_png(text: str, path: Path, size: int, fg: tuple, bg: tuple, canvas: str | None = None) -> None:
    """A small RGBA image of text on a rounded box (rendered with Pillow, so ffmpeg needs no text filter).
    `canvas`: lay the image out for this (longer) text, so a sequence of images keeps one fixed size;
    ffmpeg's overlay stops if a still-image input changes size mid-stream."""
    from PIL import Image, ImageDraw

    from .fonts import load_font

    font = load_font("Menlo", size) if _has_font("Menlo") else load_font("DejaVu Sans Mono", size)
    x0, y0, x1, y1 = font.getbbox(canvas or text)
    pad = max(4, size // 3)
    img = Image.new("RGBA", (int(x1 - x0) + 2 * pad, int(y1 - y0) + 2 * pad), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, img.width - 1, img.height - 1], radius=pad, fill=bg)
    d.text((pad - x0, pad - y0), text, font=font, fill=fg)
    img.save(path)


def _has_font(name: str) -> bool:
    from .fonts import find_font

    return find_font(name) is not None


REEL_FPS = 30
COUNTER_FPS = 2  # the running source time updates every 0.5 s


def _reel_segment(src, video: Path, a: float, b: float, width: int, height: int, encoder: str, f: Path) -> None:
    n = max(1, int(round((b - a) * REEL_FPS)))
    with tempfile.TemporaryDirectory(prefix="roughcut_reel_lbl_") as tmp:
        td = Path(tmp)
        _text_png(
            f"{src.id} · {a:.1f}s–{b:.1f}s  ({fmt_seconds(a)}–{fmt_seconds(b)})",
            td / "head.png",
            height // 18,
            (255, 220, 0, 255),
            (0, 0, 0, 180),
        )
        steps = int((b - a) * COUNTER_FPS) + 2  # always outlasts the footage; the footage ends the segment
        texts = [f"{src.id} {a + k / COUNTER_FPS:.1f}s" for k in range(steps)]
        widest = max(texts, key=len)
        for k, text in enumerate(texts):
            _text_png(text, td / f"c{k:05d}.png", height // 22, (255, 255, 255, 255), (0, 0, 0, 160), canvas=widest)
        # The label inputs deliberately outlast the footage and the result is cut to exactly n frames at
        # the very end. (Ending an overlay on its shortest input drops the last frame or two.)
        fc = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={REEL_FPS},setpts=PTS-STARTPTS,"
            f"trim=end_frame={n}[base];"
            f"[base][1:v]overlay=12:12:eof_action=repeat[h];"
            f"[h][2:v]overlay=12:H-h-12:eof_action=repeat,trim=end_frame={n}[v]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{a:.3f}",
            "-t",
            f"{b - a + 0.5:.3f}",
            "-i",
            str(video),
            "-loop",
            "1",
            "-framerate",
            str(REEL_FPS),
            "-i",
            str(td / "head.png"),
            "-framerate",
            str(COUNTER_FPS),
            "-i",
            str(td / "c%05d.png"),
        ]
        if src.info.has_audio:
            amap = "0:a:0"
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            amap = "3:a:0"
        cmd += [
            "-filter_complex",
            fc,
            "-map",
            "[v]",
            "-map",
            amap,
            *h264_args(_piece_encoder(encoder), 30),
            *PCM,
            "-af",
            f"apad,atrim=0:{n / REEL_FPS:.6f}",
            "-dn",
            "-map_metadata",
            "-1",
            str(f),
        ]
        run(cmd)


def render_cut_reel(
    project, tl: Timeline, out: Path, height: int = 360, encoder: str = "auto", max_total: float = 3600.0
) -> Path | None:
    """Everything left out, back to back. Each part shows `C003 · 12.4s–20.1s` at the top and the running
    source time at the bottom, so you can ask for any moment back by clip + time."""
    segs = reel_segments(project, tl, height, encoder, max_total)
    return join_reel(segs, out) if segs else None


def reel_segments(
    project, tl: Timeline, height: int = 360, encoder: str = "auto", max_total: float = 3600.0
) -> list[Path]:
    """The parts of the left-out reel, in order, rendered or taken from the cache."""
    ranges = unused_ranges(project, tl)
    seg_dir = project.workspace.cache_dir / "reel_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    width = int(round(height * 16 / 9 / 2) * 2)
    segs = []
    jobs: dict[Path, Callable[[Path], None]] = {}
    total = 0.0
    for src, a, b in ranges:
        if total >= max_total:
            break
        cache = SourceCache(project, src)
        video = cache.proxy or Path(src.path)
        # The clip id is part of the key because it is drawn into the picture: the same file can be
        # C003 in one project and C007 in another, and the cache is shared by the whole workspace.
        key = _segment_key("reel", _media_stamp(video), src.id, a, b, width, height, SEG_VERSION, "pil-labels-5")
        f = seg_dir / f"{key}.mov"
        if not f.is_file():
            jobs[f] = partial(_reel_segment, src, video, a, b, width, height, encoder)
        segs.append(f)
        total += b - a
    render_segments(jobs, _workers(project))
    return segs


def join_reel(segs: list[Path], out: Path) -> Path:
    """Put the parts together. The picture is copied; the hour of sound is encoded on one core, so
    this can run beside other work. ("fast" is ffmpeg's quicker AAC search, for a file that is only
    for listening back: 13 s against 20 s for an hour.)"""
    with tempfile.TemporaryDirectory(prefix="roughcut_reel_") as tmp:
        lst = Path(tmp) / "list.txt"
        lst.write_text("\n".join(concat_line(p) for p in segs))
        out.parent.mkdir(parents=True, exist_ok=True)
        run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(lst),
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-aac_coder",
                "fast",
                "-b:a",
                "96k",
                "-movflags",
                "+faststart",
                str(out),
            ]
        )
    return out
