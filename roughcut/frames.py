"""Frame treatments: an item's picture shown another way than full frame.

- `inset`: the picture small, on black (optionally with a thin white line around it);
- `bars`:  black bars above and below, for a widescreen stretch;
- `blur`:  an upright clip in the middle, with a blurred, enlarged copy of itself filling the sides.

Each reaches Resolve by the plainest means that imports reliably (see docs/resolve-compatibility.md):

- inset is the clip's own scale, the same `adjust-transform` a punch-in uses, so it stays a Zoom
  value on the clip in Resolve;
- bars, and the line around an inset, are transparent clips on V2, made like labels: delete or
  trim them in Resolve and the footage underneath is untouched;
- blur cannot be written as an effect Resolve would rebuild, so the picture is rendered to a new
  clip (ProRes, at the timeline's size and rate, with a second of spare footage at each end where
  the camera file has it) and the timeline uses that clip in place of the camera file.

All of them are drawn in the preview too.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw

from .media import run
from .safety import own_folder

if TYPE_CHECKING:
    from .build import Piece, Timeline

log = logging.getLogger("roughcut")

KINDS = ("inset", "bars", "blur")
FOLDER = "frames"  # in the project, beside labels/: files the FCPXML of every version points at
HANDLE_S = 1.0  # spare footage rendered before and after a blurred-sides clip
RENDER_VERSION = 1

# What each kind may set, with (lowest, highest, default).
_OPTIONS: dict[str, dict[str, tuple[float, float, float]]] = {
    "inset": {"scale": (0.2, 0.95, 0.8), "border": (0.0, 0.02, 0.0)},
    "bars": {"ratio": (1.2, 4.0, 2.39)},
    "blur": {},
}


@dataclass(frozen=True)
class Frame:
    kind: str
    scale: float = 0.8  # inset: the picture's size, as a share of the frame
    border: float = 0.0  # inset: a white line around the picture, as a share of the frame height
    ratio: float = 2.39  # bars: the shape of the picture left between them (width / height)

    @property
    def name(self) -> str:
        if self.kind == "inset":
            return f"small on black ({self.scale:.0%})" + (", outlined" if self.border else "")
        if self.kind == "bars":
            return f"widescreen bars ({self.ratio:g}:1)"
        return "blurred sides"

    def as_plan(self) -> str | dict[str, Any]:
        """As it would be written in plan.json."""
        changed = {k: getattr(self, k) for k, (_lo, _hi, default) in _OPTIONS[self.kind].items()}
        changed = {k: v for k, v in changed.items() if v != _OPTIONS[self.kind][k][2]}
        return {"kind": self.kind, **changed} if changed else self.kind


def parse(value: object, where: str, errs: list[str]) -> Frame | None:
    """An item's `frame`: a kind ("inset", "bars", "blur"), or {"kind": …, options}. Problems go to
    `errs`, each naming the key."""
    if value is None:
        return None
    kinds = ", ".join(KINDS)
    if isinstance(value, str):
        if value not in KINDS:
            errs.append(f"{where}: must be one of {kinds}, got {value!r}")
            return None
        return Frame(value)
    if not isinstance(value, dict):
        errs.append(f'{where}: one of {kinds}, or an object like {{"kind": "inset", "scale": 0.7}}')
        return None
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        errs.append(f"{where}.kind: must be one of {kinds}, got {kind!r}")
        return None
    options = _OPTIONS[kind]
    unknown = sorted(str(k) for k in set(value) - {"kind", *options})
    if unknown:
        allowed = ", ".join(sorted(options)) if options else "it has no options"
        errs.append(f"{where}: {kind} does not take {', '.join(unknown)} ({allowed})")
    given: dict[str, float] = {}
    for key, (lo, hi, _default) in options.items():
        if key not in value:
            continue
        v = value[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            errs.append(f"{where}.{key}: a number from {lo:g} to {hi:g}, got {v!r}")
        else:
            given[key] = float(v)
    return Frame(kind, **given)


# ---------------------------------------------------------------- what the timeline needs


@dataclass
class FrameCue:
    """A transparent clip over the picture: widescreen bars, or the line around an inset."""

    frame: Frame
    tl_start: int
    tl_dur: int
    items: list[int]
    box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)  # the picture: x, y, w, h as shares of the frame
    file: Path | None = None

    @property
    def text(self) -> str:
        return "widescreen bars" if self.frame.kind == "bars" else "outline"


def picture_box(
    src_w: int, src_h: int, width: int, height: int, scale: float = 1.0
) -> tuple[float, float, float, float]:
    """Where a clip's picture sits when it is fitted into the frame and then scaled about the
    centre: x, y, w, h as shares of the frame."""
    if not src_w or not src_h:
        w = h = 1.0
    elif src_w * height >= src_h * width:  # as wide as the frame, or wider: fills the width
        w, h = 1.0, (src_h * width) / (src_w * height)
    else:
        w, h = (src_w * height) / (src_h * width), 1.0
    w, h = w * scale, h * scale
    return ((1 - w) / 2, (1 - h) / 2, w, h)


def has_sides(piece: Piece, tl: Timeline) -> bool:
    """Whether the clip is narrower than the frame, so there are sides to fill."""
    info = piece.src.info
    return bool(info.width and info.height) and info.width * tl.height < info.height * tl.width * 0.98


def check(tl: Timeline) -> None:
    """Drop treatments that would do nothing, with a warning that says why."""
    from .build import Piece

    told: set[tuple[int, str]] = set()
    for pc in tl.elements:
        if not isinstance(pc, Piece) or pc.frame is None:
            continue
        why = ""
        if pc.frame.kind == "blur" and not has_sides(pc, tl):
            info = pc.src.info
            why = (
                f"blurred sides are for upright clips, and {pc.clip} ({info.width}×{info.height}) fills the "
                f"{tl.width}×{tl.height} frame: shown as it is"
            )
        elif pc.frame.kind == "bars" and pc.frame.ratio <= tl.width / tl.height + 0.01:
            why = (
                f"bars for a {pc.frame.ratio:g}:1 picture hide nothing on a {tl.width}×{tl.height} timeline "
                f"({tl.width / tl.height:.2f}:1): left out. Use a wider ratio, such as 2.39"
            )
        if why:
            if (pc.item, pc.frame.kind) not in told:
                tl.warnings.append(f"item {pc.item}: {why}")
                told.add((pc.item, pc.frame.kind))
            pc.frame = None


def cues(tl: Timeline) -> list[FrameCue]:
    """The transparent clips the treatments need: one set of bars over each unbroken stretch of
    pieces that share them, and one outline per stretch of an inset picture that asks for it."""
    from .build import Piece

    out: list[FrameCue] = []
    for pc in tl.elements:
        if not isinstance(pc, Piece) or pc.frame is None:
            continue
        fr = pc.frame
        if fr.kind == "bars":
            box = (0.0, 0.0, 1.0, 1.0)
        elif fr.kind == "inset" and fr.border:
            box = picture_box(pc.src.info.width, pc.src.info.height, tl.width, tl.height, fr.scale)
        else:
            continue
        last = out[-1] if out else None
        if last and last.frame == fr and last.box == box and last.tl_start + last.tl_dur == pc.tl_start:
            last.tl_dur += pc.tl_dur
            if pc.item not in last.items:
                last.items.append(pc.item)
        else:
            out.append(FrameCue(fr, pc.tl_start, pc.tl_dur, [pc.item], box))
    return out


def keep_labels_clear(tl: Timeline) -> None:
    """A label shown while bars are up must not sit on a bar: note how much of the frame the bars
    take, and the label is drawn that much further in (see overlays.render_label)."""
    for ov in tl.overlays:
        for cue in tl.frames:
            if (
                cue.frame.kind == "bars"
                and cue.tl_start < ov.tl_start + ov.tl_dur
                and ov.tl_start < cue.tl_start + cue.tl_dur
            ):
                ov.clear = max(ov.clear, bar_height(cue.frame.ratio, tl.width, tl.height) / tl.height)


# ---------------------------------------------------------------- drawing


def overlay_image(cue: FrameCue, width: int, height: int) -> Image.Image:
    """The full-frame transparent picture of a cue: two black bars, or a white outline."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if cue.frame.kind == "bars":
        bar = bar_height(cue.frame.ratio, width, height)
        if bar:
            draw.rectangle([0, 0, width, bar - 1], fill=(0, 0, 0, 255))
            draw.rectangle([0, height - bar, width, height], fill=(0, 0, 0, 255))
        return img
    x, y, w, h = cue.box
    line = max(1, round(cue.frame.border * height))
    x0, y0 = round(x * width), round(y * height)
    x1, y1 = round((x + w) * width) - 1, round((y + h) * height) - 1
    # The line sits just outside the picture, so none of the picture is covered.
    draw.rectangle([x0 - line, y0 - line, x1 + line, y1 + line], outline=(255, 255, 255, 255), width=line)
    return img


def bar_height(ratio: float, width: int, height: int) -> int:
    """Pixels of each bar that leave a `ratio`:1 picture in the middle."""
    return max(0, round((height - width / ratio) / 2))


def _key(*parts: object) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:12]


def render_overlay(cue: FrameCue, out_dir: Path, rate: Fraction, width: int, height: int) -> Path:
    """The cue as a ProRes 4444 clip with transparency, exactly as long as its place in the timeline.
    Named by its content, so the same bars are made once."""
    key = _key(cue.frame.kind, cue.frame.ratio, cue.frame.border, cue.box, str(rate), width, height, cue.tl_dur)
    mov = out_dir / f"{cue.frame.kind}_{key}.mov"
    if mov.is_file():
        return mov
    with tempfile.TemporaryDirectory(prefix="roughcut_frame_") as tmp:
        png = Path(tmp) / "frame.png"
        overlay_image(cue, width, height).save(png, compress_level=1)
        part = mov.with_name(f"{mov.stem}.{os.getpid()}.part.mov")
        try:
            run(
                [
                    *("ffmpeg", "-y", "-v", "error", "-loop", "1"),
                    *("-framerate", f"{rate.numerator}/{rate.denominator}", "-i", str(png)),
                    *("-frames:v", str(cue.tl_dur)),
                    *("-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"),
                    *("-vendor", "apl0", "-qscale:v", "9", str(part)),
                ]
            )
            part.replace(mov)
        finally:
            part.unlink(missing_ok=True)
    return mov


def blur_filter(width: int, height: int, rate: Fraction, frames: int) -> str:
    """ffmpeg filter graph, from `[0:v]` to `[v]`: the picture fitted into the frame over an enlarged,
    blurred, slightly darkened copy of itself. The copy is blurred small and scaled up: the same
    look as blurring it full size, many times faster."""
    small_w, small_h = max(2, width // 8 * 2), max(2, height // 8 * 2)
    return (
        f"[0:v]setpts=PTS-STARTPTS,fps={rate.numerator}/{rate.denominator},split[a][b];"
        f"[a]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,crop={small_w}:{small_h},"
        f"gblur=sigma={max(4, small_h // 28)},eq=brightness=-0.07:saturation=0.9,"
        f"scale={width}:{height}:flags=bilinear[bg];"
        f"[b]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,trim=end_frame={frames},setpts=PTS-STARTPTS[v]"
    )


def blur_span(piece: Piece, rate: Fraction) -> tuple[int, int, int]:
    """Which camera frames a blurred-sides clip is rendered from: (first camera frame, timeline frames
    of spare footage before the piece, timeline frames in all). Spare footage is only added when
    every timeline frame is a whole number of camera frames, so the piece itself starts exactly on
    its frame."""
    info = piece.src.info
    step = info.fps / rate  # camera frames per timeline frame
    if step.denominator != 1 or step < 1:
        return piece.src_in_f, 0, piece.tl_dur
    per = int(step)
    want = int(HANDLE_S * float(rate))
    head = min(want, piece.src_in_f // per)
    total = int(round(info.duration * float(info.fps)))
    tail = max(0, min(want, (total - piece.src_in_f) // per - piece.tl_dur))
    return piece.src_in_f - head * per, head, head + piece.tl_dur + tail


def render_blur(piece: Piece, out_dir: Path, rate: Fraction, width: int, height: int) -> tuple[Path, int]:
    """Render the piece with blurred sides. Returns the clip and the timeline frames of spare
    footage at its start (where the piece begins in it)."""
    info = piece.src.info
    first, head, frames = blur_span(piece, rate)
    stat = Path(piece.src.path).stat()
    key = _key(
        "blur", piece.src.path, stat.st_size, stat.st_mtime_ns, first, frames, str(rate), width, height, RENDER_VERSION
    )
    mov = out_dir / f"blur_{piece.clip}_{key}.mov"
    if mov.is_file():
        return mov, head
    # A quarter of a frame early: the first frame decoded is then `first`, whatever the rounding.
    seek = max(0.0, (first - 0.25) / float(info.fps))
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{seek:.6f}", "-i", piece.src.path]
    cmd += ["-filter_complex", blur_filter(width, height, rate, frames), "-map", "[v]"]
    if info.has_audio:
        secs = frames / float(rate)
        cmd += ["-map", "0:a:0", "-af", f"asetpts=PTS-STARTPTS,aresample=48000,apad,atrim=0:{secs:.6f}"]
        cmd += ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
    # ProRes 422 LT: edits smoothly in Resolve and is the kind of file the labels already are.
    cmd += ["-c:v", "prores_ks", "-profile:v", "1", "-pix_fmt", "yuv422p10le", "-vendor", "apl0"]
    cmd += ["-dn", "-map_metadata", "-1"]
    part = mov.with_name(f"{mov.stem}.{os.getpid()}.part.mov")
    try:
        run([*cmd, str(part)])
        part.replace(mov)
    finally:
        part.unlink(missing_ok=True)
    return mov, head


def render_all(tl: Timeline, out_dir: Path) -> list[str]:
    """Make every file the treatments need and note them on the timeline. Returns what failed."""
    from .build import Piece

    blurred = [pc for pc in tl.elements if isinstance(pc, Piece) and pc.frame and pc.frame.kind == "blur"]
    if not tl.frames and not blurred:
        return []
    own_folder(out_dir)
    errors = []
    for cue in tl.frames:
        try:
            cue.file = render_overlay(cue, out_dir, tl.rate, tl.width, tl.height)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            errors.append(f"item {cue.items[0]}: could not make the {cue.text}: {e}")
    for pc in blurred:
        try:
            pc.rendered, pc.rendered_in = render_blur(pc, out_dir, tl.rate, tl.width, tl.height)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            errors.append(f"item {pc.item}: could not render {pc.clip} with blurred sides: {e}")
    return errors


def notes(tl: Timeline) -> list[str]:
    """Lines for report.md: which items are shown in a frame, and what that means in Resolve."""
    from .build import Piece

    by_item: dict[int, Piece] = {}
    for pc in tl.elements:
        if isinstance(pc, Piece) and pc.frame is not None:
            by_item.setdefault(pc.item, pc)
    out = []
    for item, pc in sorted(by_item.items()):
        fr = pc.frame
        assert fr is not None
        if fr.kind == "inset":
            how = f"the clip's Zoom is {fr.scale:.2f} in Resolve" + (
                "; the outline is a clip on V2" if fr.border else ""
            )
        elif fr.kind == "bars":
            how = "the bars are a clip on V2 over the footage: trim or delete it freely"
        else:
            where = f"`{FOLDER}/{pc.rendered.name}`" if pc.rendered else f"`{FOLDER}/`"
            how = (
                f"rendered as a new clip ({where}), since Resolve cannot rebuild the blur from the timeline file. "
                "It is a finished picture with about a second to spare at each end; to use another part of "
                "the camera file, change the plan and build again"
            )
        out.append(f"- item {item} ({pc.clip}): {fr.name}. In Resolve: {how}.")
    return out
