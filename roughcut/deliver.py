"""Everything written next to the FCPXML: captions (.srt), YouTube chapters,
a low-res preview of the edit, and a reel of everything that was left out."""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from pathlib import Path

from .analyze import SourceCache
from .build import Black, Piece, Timeline
from .media import h264_args, run
from .timebase import fmt_seconds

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


def write_chapters(tl: Timeline, path: Path) -> Path | None:
    """YouTube chapters from labels marked "chapter": true. YouTube needs 0:00 first and >= 10 s apart."""
    chapters = sorted(((ov.tl_start / float(tl.rate), ov.text) for ov in tl.overlays if ov.chapter))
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


def _segment_key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, default=str).encode()).hexdigest()[:16]


def render_preview(project, tl: Timeline, out: Path, height: int = 540, encoder: str = "auto") -> Path:
    """Low-res render of the whole edit, including punch-ins, volume changes, black beats and labels.
    Segments are cached by content, so after a small plan change only the changed pieces re-render."""
    rate = f"{tl.rate.numerator}/{tl.rate.denominator}"
    width = int(round(height * tl.width / tl.height / 2) * 2)
    seg_dir = project.workspace.cache_dir / "preview_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    segs: list[Path] = []
    fade = 0.02  # 20 ms audio fades so preview cuts don't click
    for el in tl.elements:
        secs = el.tl_dur / float(tl.rate)
        if isinstance(el, Black):
            key = _segment_key("black", el.tl_dur, rate, width, height, SEG_VERSION)
            f = seg_dir / f"{key}.mov"
            if not f.is_file():
                run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={width}x{height}:r={rate}",
                     "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-vf", f"trim=end_frame={el.tl_dur}",
                     "-af", f"atrim=0:{secs:.6f}", *h264_args(encoder, 26), *PCM, "-dn", str(f)])
            segs.append(f)
            continue
        pc: Piece = el
        cache = SourceCache(project, pc.src)
        src = cache.proxy or Path(pc.src.path)
        key = _segment_key("piece", str(src), pc.src_in, el.tl_dur, pc.scale, pc.volume_db, rate, width, height,
                           SEG_VERSION)
        f = seg_dir / f"{key}.mov"
        if not f.is_file():
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                  f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
            if pc.scale > 1.0001:
                sw, sh = int(width * pc.scale) // 2 * 2, int(height * pc.scale) // 2 * 2
                vf += f",scale={sw}:{sh},crop={width}:{height}"
            vf += f",fps={rate},setpts=PTS-STARTPTS,trim=end_frame={el.tl_dur}"
            vol = "" if pc.volume_db is None else f"volume={pc.volume_db}dB,"
            # Audio exactly as long as the video (apad + atrim), with 20 ms fades so cuts don't click.
            af = (f"asetpts=PTS-STARTPTS,{vol}aresample=48000,afade=t=in:st=0:d={fade},"
                  f"afade=t=out:st={max(0.0, secs - fade):.4f}:d={fade},apad,atrim=0:{secs:.6f}")
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{pc.src_in:.4f}", "-i", str(src)]
            if pc.src.info.has_audio:
                cmd += ["-map", "0:v:0", "-map", "0:a:0", "-af", af]
            else:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v:0", "-map", "1:a:0",
                        "-af", f"atrim=0:{secs:.6f}"]
            cmd += ["-vf", vf, *h264_args(encoder, 26), *PCM, "-dn", "-map_metadata", "-1", str(f)]
            run(cmd)
        segs.append(f)

    with tempfile.TemporaryDirectory(prefix="roughcut_preview_") as tmp:
        lst = Path(tmp) / "list.txt"
        lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in segs))
        base = Path(tmp) / "base.mov"
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(base)])
        out.parent.mkdir(parents=True, exist_ok=True)
        _composite(tl, base, out, width, height, encoder)
    return out


def _composite(tl: Timeline, base: Path, out: Path, width: int, height: int, encoder: str) -> None:
    """Burn labels (their real animated ProRes clips) and music into the preview.
    Each label input is time-shifted to its slot (-itsoffset) so it is only decoded while on screen;
    labels go in batches so a long vlog doesn't build one enormous filter graph."""
    overlays = [ov for ov in tl.overlays if ov.file is not None]
    rate = float(tl.rate)
    batch = 24
    with tempfile.TemporaryDirectory(prefix="roughcut_comp_") as tmp:
        current = base
        for k in range(0, len(overlays), batch):
            chunk = overlays[k:k + batch]
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(current)]
            filters, last = [], "[0:v]"
            for j, ov in enumerate(chunk, start=1):
                cmd += ["-itsoffset", f"{ov.tl_start / rate:.4f}", "-i", str(ov.file)]
                filters.append(f"[{j}:v]scale={width}:{height},format=yuva420p[o{j}]")
                filters.append(f"{last}[o{j}]overlay=0:0:eof_action=pass:format=auto[v{j}]")
                last = f"[v{j}]"
            nxt = Path(tmp) / f"pass{k // batch}.mov"
            cmd += ["-filter_complex", ";".join(filters), "-map", last, "-map", "0:a", *h264_args(encoder, 22),
                    "-c:a", "copy", str(nxt)]
            run(cmd)
            current = nxt
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(current)]
        if tl.music:
            filters = []
            inputs = ["[0:a]"]
            for j, mu in enumerate(tl.music, start=1):
                cmd += ["-ss", f"{mu.file_in:.3f}", "-i", str(mu.file)]
                t0, d = mu.tl_start / rate, mu.tl_dur / rate
                filters.append(f"[{j}:a]atrim=0:{d:.3f},volume={mu.gain_db}dB,aresample=48000,"
                               f"adelay={int(round(t0 * 1000))}:all=1[m{j}]")
                inputs.append(f"[m{j}]")
            filters.append("".join(inputs) + f"amix=inputs={len(inputs)}:duration=first:normalize=0[aout]")
            cmd += ["-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[aout]"]
        cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
        run(cmd)


# ---------------------------------------------------------------- cut reel

def unused_ranges(project, tl: Timeline, min_len: float = 1.0) -> list[tuple[object, float, float]]:
    """Source stretches that are not in the edit (excluding tiny pause trims)."""
    out = []
    used: dict[str, list[tuple[float, float]]] = {}
    for pc in tl.pieces:
        used.setdefault(pc.clip, []).append((pc.src_in, pc.src_out))
    for src in project.sources:
        if src.missing:
            continue
        spans = sorted(used.get(src.id, []))
        cur = 0.0
        for a, b in spans + [(src.info.duration, src.info.duration)]:
            if a - cur >= min_len:
                out.append((src, cur, a))
            cur = max(cur, b)
    return out


def render_cut_reel(project, tl: Timeline, out: Path, height: int = 360, encoder: str = "auto",
                    max_total: float = 3600.0) -> Path | None:
    """Everything left out, back to back, each part labelled `C003 · 1:23.4–1:31.0` so you can ask for it back."""
    from .fonts import find_font

    ranges = unused_ranges(project, tl)
    if not ranges:
        return None
    seg_dir = project.workspace.cache_dir / "reel_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    width = int(round(height * 16 / 9 / 2) * 2)
    font = find_font("DejaVu Sans Mono") or find_font("Menlo") or find_font(None)
    segs = []
    total = 0.0
    for src, a, b in ranges:
        if total >= max_total:
            break
        cache = SourceCache(project, src)
        video = cache.proxy or Path(src.path)
        label = f"{src.id} · {a:.1f}s–{b:.1f}s ({fmt_seconds(a)}–{fmt_seconds(b)})".replace(":", r"\:")
        key = _segment_key("reel", str(video), a, b, width, height, SEG_VERSION)
        f = seg_dir / f"{key}.mov"
        if not f.is_file():
            draw = (f"drawtext=fontfile='{font}':text='{label}':x=12:y=12:fontsize={height // 18}:fontcolor=yellow:"
                    f"box=1:boxcolor=black@0.7:boxborderw=6," if font else "")
            draw += (f"drawtext=fontfile='{font}':text='%{{pts\\:hms}}':x=12:y=h-th-12:fontsize={height // 22}:"
                     f"fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=4" if font else "null")
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
                  f"setsar=1,fps=30,setpts=PTS-STARTPTS+{a}/TB,{draw},setpts=PTS-STARTPTS")
            if not font:
                vf = vf.replace(",null", "")
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", str(video)]
            if src.info.has_audio:
                cmd += ["-map", "0:v:0", "-map", "0:a:0"]
            else:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v:0", "-map", "1:a:0"]
            n = max(1, int(round((b - a) * 30)))
            cmd += ["-t", f"{b - a + 0.5:.3f}", "-vf", vf + f",trim=end_frame={n}", *h264_args(encoder, 30), *PCM,
                    "-af", f"apad,atrim=0:{n / 30:.6f}", "-dn", "-map_metadata", "-1", str(f)]
            run(cmd)
        segs.append(f)
        total += b - a
    with tempfile.TemporaryDirectory(prefix="roughcut_reel_") as tmp:
        lst = Path(tmp) / "list.txt"
        lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in segs))
        out.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "copy",
             "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(out)])
    return out
