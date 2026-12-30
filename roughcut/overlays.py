"""On-screen labels rendered as transparent ProRes 4444 clips (plus a PNG of each).

They land on V2 of the Resolve timeline as ordinary clips, so you can move,
trim, delete or restyle them without re-rendering anything. Styles come from
built-in presets, then your taste (`roughcut taste style ...`), then the plan.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .fonts import emoji_font_path, find_font, load_font, split_by_font, split_emoji
from .media import concat_line, run

log = logging.getLogger("roughcut")

PRESETS: dict[str, dict] = {
    # place / location name, lower left, editorial serif italic
    "place": {
        "font": "Playfair Display Italic",
        "size": 0.052,
        "color": "#FFFFFF",
        "pos": "bottom-left",
        "margin": 0.06,
        "shadow": 0.6,
        "case": "lower",
        "animation": "fade",
    },
    # day / chapter title, big and centred
    "day": {
        "font": "Fredoka",
        "variation": "SemiBold",
        "size": 0.11,
        "color": "#FFFFFF",
        "pos": "center",
        "shadow": 0.7,
        "case": "lower",
        "animation": "type",
    },
    # series / episode title
    "title": {
        "font": "Playfair Display",
        "size": 0.09,
        "color": "#FFFFFF",
        "pos": "center",
        "shadow": 0.7,
        "animation": "fade",
    },
    # handwritten side note
    "note": {
        "font": "Caveat",
        "size": 0.065,
        "color": "#FFFFFF",
        "pos": "top-left",
        "margin": 0.06,
        "shadow": 0.6,
        "case": "lower",
        "animation": "pop",
    },
    # small diary-style caption, bottom centre
    "caption": {
        "font": "Jost",
        "size": 0.036,
        "color": "#FFFFFF",
        "pos": "bottom",
        "margin": 0.075,
        "shadow": 0.7,
        "case": "lower",
        "animation": "fade",
    },
    # a dish: its local name, what it is in plain English, and the price, one under the other
    "dish": {
        "font": "Jost",
        "variation": "Medium",
        "size": 0.05,
        "color": "#FFFFFF",
        "pos": "bottom-left",
        "margin": 0.06,
        "shadow": 0.7,
        "case": "none",
        "line_spacing": 1.18,
        "animation": "fade",
        "lines": [{}, {"scale": 0.62, "color": "#FFFFFFD9"}, {"scale": 0.62, "color": "#FFD84D"}],
    },
    # clock / time stamp
    "time": {
        "font": "DIN Condensed",
        "size": 0.07,
        "color": "#FFFFFF",
        "pos": "top-right",
        "margin": 0.06,
        "shadow": 0.5,
        "case": "lower",
        "animation": "type",
    },
    # a text card: a sentence in the middle of a black beat, as typed
    "card": {
        "font": "Jost",
        "size": 0.058,
        "color": "#FFFFFF",
        "pos": "center",
        "align": "center",
        "shadow": 0.0,
        "max_width": 0.7,
        "animation": "fade",
        "fade": 0.3,
    },
    # big reaction text in the middle of the frame
    "reaction": {
        "font": "Playfair Display Italic",
        "size": 0.1,
        "color": "#FFFFFFDD",
        "pos": "center",
        "shadow": 0.4,
        "case": "lower",
        "animation": "pop",
    },
}

DEFAULTS = {
    "font": None,
    "variation": None,
    "size": 0.05,
    "color": "#FFFFFF",
    "pos": "bottom-left",
    "margin": 0.06,
    "shadow": 0.6,
    "stroke": 0.0,
    "stroke_color": "#000000",
    "bg": None,
    "pad": 0.4,
    "radius": 0.5,
    "case": None,
    "align": "left",
    "line_spacing": 1.15,
    "lines": None,
    "animation": "fade",
    "fade": 0.2,
    "x": None,
    "y": None,
    "max_width": None,
}

POSITIONS = {"center", "top", "bottom", "left", "right", "top-left", "top-right", "bottom-left", "bottom-right"}


# What each style value may be. Numbers: (lowest, highest), as shares of the frame height or of the
# text size (see plan-schema.md); fade is in seconds.
_NUMBERS: dict[str, tuple[float, float]] = {
    "size": (0.005, 1),
    "margin": (0, 0.5),
    "shadow": (0, 1),
    "stroke": (0, 1),
    "pad": (0, 5),
    "radius": (0, 5),
    "line_spacing": (0.3, 5),
    "fade": (0, 5),
    "x": (-1, 2),
    "y": (-1, 2),
    "max_width": (0.05, 1),
}
_WORDS: dict[str, tuple[str, ...]] = {
    "case": ("lower", "upper", "title", "none"),
    "align": ("left", "center", "right"),
    "animation": ("none", "fade", "type", "pop"),
    "pos": tuple(sorted(POSITIONS)),
}
_OPTIONAL = {"font", "variation", "bg", "case", "x", "y", "max_width", "lines"}  # may be null
# What one line of a label may change (style key `lines`, a list: first entry for the first line…).
_LINE_KEYS = {"scale", "font", "variation", "color", "case"}


def _check_style(st: dict) -> None:
    for key, v in st.items():
        if v is None and key in _OPTIONAL:
            continue
        if key == "lines":
            _check_lines(v)
        elif key in _NUMBERS:
            lo, hi = _NUMBERS[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"style {key} must be a number from {lo:g} to {hi:g}, got {v!r}")
        elif key in _WORDS:
            if not isinstance(v, str) or v not in _WORDS[key]:
                raise ValueError(f"style {key} must be one of {', '.join(_WORDS[key])}, got {v!r}")
        elif not isinstance(v, str):
            raise ValueError(f"style {key} must be text, got {v!r}")
        elif key in ("color", "stroke_color", "bg"):
            _rgba(v)


def _check_lines(v: object) -> None:
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise ValueError('style lines must be a list with one object per line, like [{}, {"scale": 0.6}]')
    for n, line in enumerate(v, start=1):
        unknown = set(line) - _LINE_KEYS
        if unknown:
            raise ValueError(
                f"style lines[{n}]: unknown key(s) {', '.join(sorted(map(str, unknown)))} "
                f"(allowed: {', '.join(sorted(_LINE_KEYS))})"
            )
        scale = line.get("scale", 1.0)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0.1 <= scale <= 5:
            raise ValueError(f"style lines[{n}].scale must be a number from 0.1 to 5, got {scale!r}")
        _check_style({k: x for k, x in line.items() if k != "scale"})


def _line_style(st: dict, index: int) -> dict:
    """The style of one line of a label: the label's, with what `lines` changes for that line."""
    over = (st["lines"] or [])[index] if index < len(st["lines"] or []) else {}
    out = {**st, **{k: v for k, v in over.items() if k != "scale"}}
    out["size"] = st["size"] * over.get("scale", 1.0)
    return out


def _fonts_of(st: dict) -> list[str | None]:
    """The fonts a label asks for: its own, then any that one of its lines names."""
    return [st["font"], *[line["font"] for line in st["lines"] or [] if line.get("font")]]


def resolve_style(style: str | dict, taste_styles: dict[str, dict] | None = None) -> dict:
    taste_styles = taste_styles or {}
    out = dict(DEFAULTS)
    if isinstance(style, str):
        if style not in PRESETS and style not in taste_styles:
            raise ValueError(f"unknown label style {style!r} (presets: {', '.join(sorted({*PRESETS, *taste_styles}))})")
        out.update(PRESETS.get(style, {}))
        out.update(taste_styles.get(style, {}))
    else:
        base = style.get("preset")
        if base:
            if not isinstance(base, str) or (base not in PRESETS and base not in taste_styles):
                raise ValueError(
                    f"unknown label style preset {base!r} (presets: {', '.join(sorted({*PRESETS, *taste_styles}))})"
                )
            out.update(PRESETS.get(base, {}))
            out.update(taste_styles.get(base, {}))
        out.update({k: v for k, v in style.items() if k != "preset"})
    unknown = set(out) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown style key(s): {', '.join(sorted(unknown))} (allowed: {', '.join(sorted(DEFAULTS))})")
    _check_style(out)
    return out


def _rgba(c: str | None) -> tuple[int, int, int, int] | None:
    if not c:
        return None
    given, c = c, c.lstrip("#")
    if len(c) == 6:
        c += "FF"
    if len(c) != 8 or not all(x in "0123456789abcdefABCDEF" for x in c):
        raise ValueError(f"colour must be #RRGGBB or #RRGGBBAA, got {given}")
    return tuple(int(c[i : i + 2], 16) for i in (0, 2, 4, 6))  # type: ignore[return-value]


def _apply_case(text: str, case: str | None) -> str:
    if case == "lower":
        return text.lower()
    if case == "upper":
        return text.upper()
    if case == "title":
        return text.title()
    return text


@lru_cache(maxsize=4)
def _emoji_font() -> tuple[ImageFont.FreeTypeFont, int] | None:
    path = emoji_font_path()
    if not path:
        return None
    for size in (160, 137, 109, 96, 64, 48):
        try:
            return ImageFont.truetype(path, size), size
        except OSError:
            continue
    return None


def _emoji_image(seq: str, height: int) -> Image.Image | None:
    ef = _emoji_font()
    if ef is None:
        return None
    font, size = ef
    img = Image.new("RGBA", (int(size * 1.6), int(size * 1.4)), (0, 0, 0, 0))
    try:
        ImageDraw.Draw(img).text((0, 0), seq, font=font, embedded_color=True)
    except Exception:
        return None
    bbox = img.getbbox()
    if not bbox:
        return None
    img = img.crop(bbox)
    scale = height / img.height
    return img.resize((max(1, int(img.width * scale)), height), Image.Resampling.LANCZOS)


def wrap(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, limit: float) -> str:
    """`text` with line breaks put in place of spaces so that no line is wider than `limit` pixels.
    Line breaks already there are kept, and the text keeps its length: only spaces change."""
    out = []
    for line in text.split("\n"):
        words, cur = line.split(" "), ""
        rows = []
        for w in words:
            trial = f"{cur} {w}" if cur else w
            if cur and font.getlength(trial) > limit:
                rows.append(cur)
                cur = w
            else:
                cur = trial
        rows.append(cur)
        out.append("\n".join(rows))
    return "\n".join(out)


def render_text(text: str, st: dict, width: int, height: int, chars: int | None = None) -> Image.Image:
    """Full-frame RGBA image with the label drawn. `chars` limits visible characters (typewriter).

    Each line may have its own size, font, colour and case (style `lines`). A character the line's
    font cannot write is drawn in one that can, at the same size, on the same baseline."""
    # A line too wide for `max_width` is wrapped in its own font, and its rows keep its look.
    cased: list[str] = []
    styles: list[dict] = []
    for i, line in enumerate(text.split("\n")):
        ls = _line_style(st, i)
        line = _apply_case(line, ls["case"])
        if st["max_width"]:
            line = wrap(
                line, load_font(ls["font"], max(8, int(ls["size"] * height)), ls["variation"]), st["max_width"] * width
            )
        for row in line.split("\n"):
            cased.append(row)
            styles.append(ls)
    if chars is not None:  # typed on: the first `chars` characters, counting line breaks
        left, cut = chars, []
        for line in cased:
            if left < 0:
                break
            cut.append(line[:left])
            left -= len(line) + 1
        cased = cut
    size = max(8, int(st["size"] * height))  # the label's own size: margins, padding and shadow follow it

    # Lay out runs line by line. A run is (what to draw, x offset, its font).
    laid: list[list[tuple[str | Image.Image, int, ImageFont.FreeTypeFont | None]]] = []
    widths: list[int] = []
    tops: list[int] = []
    metrics: list[tuple[int, int, tuple[int, int, int, int] | None, int]] = []  # ascent, px, colour, stroke
    y = 0
    for line, ls in zip(cased, styles):
        px = max(8, int(ls["size"] * height))
        font = load_font(ls["font"], px, ls["variation"])
        font_file = find_font(ls["font"]) or find_font(None)
        ascent, descent = font.getmetrics()
        runs: list[tuple[str | Image.Image, int, ImageFont.FreeTypeFont | None]] = []
        w = 0
        for run_text, is_emoji in split_emoji(line):
            if is_emoji:
                img = _emoji_image(run_text, int(px * 0.92))
                if img is None:
                    continue
                runs.append((img, w, None))
                w += img.width + int(px * 0.08)
                continue
            for part, other in split_by_font(run_text, font_file):
                use = font if other is None else _fallback_font(other, px)
                runs.append((part, w, use))
                w += int(use.getlength(part))
        laid.append(runs)
        widths.append(w)
        tops.append(y)
        metrics.append((ascent, px, _rgba(ls["color"]), int(st["stroke"] * px)))
        y += int((ascent + descent) * st["line_spacing"])
    block_w = max(widths) if widths else 0
    block_h = y
    stroke_color = _rgba(st["stroke_color"])

    margin = int(st["margin"] * height)
    pos = st["pos"]
    if st["x"] is not None:
        x0 = int(st["x"] * width - block_w / 2)
    elif "left" in pos:
        x0 = margin
    elif "right" in pos:
        x0 = width - margin - block_w
    else:
        x0 = (width - block_w) // 2
    if st["y"] is not None:
        y0 = int(st["y"] * height - block_h / 2)
    elif pos.startswith("top"):
        y0 = margin
    elif pos.startswith("bottom"):
        y0 = height - margin - block_h
    else:
        y0 = (height - block_h) // 2

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    bg = _rgba(st["bg"])
    if bg and block_w:
        pad = int(st["pad"] * size)
        ImageDraw.Draw(canvas).rounded_rectangle(
            [x0 - pad, y0 - pad // 2, x0 + block_w + pad, y0 + block_h + pad // 2],
            radius=int(st["radius"] * (block_h + pad)),
            fill=bg,
        )

    text_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(text_layer)
    for li, runs in enumerate(laid):
        ascent, px, color, stroke = metrics[li]
        lx = x0
        if st["align"] == "center" or pos in ("center", "top", "bottom"):
            lx = x0 + (block_w - widths[li]) // 2
        elif st["align"] == "right":
            lx = x0 + block_w - widths[li]
        ly = y0 + tops[li]
        for payload, off, font_used in runs:
            if isinstance(payload, str):
                # On the baseline ("ls"), so a run in a fallback font sits level with the rest.
                draw.text(
                    (lx + off, ly + ascent),
                    payload,
                    font=font_used,
                    fill=color,
                    stroke_width=stroke,
                    stroke_fill=stroke_color,
                    anchor="ls",
                )
            else:
                down = max(0, (ascent - payload.height) // 2 + int(px * 0.08))
                text_layer.alpha_composite(payload, (lx + off, ly + down))

    if st["shadow"]:
        alpha = text_layer.getchannel("A")
        shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        shadow.putalpha(alpha.point(lambda a: int(a * float(st["shadow"]))))
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(2, size // 10)))
        canvas.alpha_composite(shadow, (0, max(1, size // 25)))
    canvas.alpha_composite(text_layer)
    return canvas


@lru_cache(maxsize=32)
def _fallback_font(path: str, px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, px)


def _frames(text: str, st: dict, width: int, height: int, n_frames: int, rate: Fraction):
    """Yield (image, frames_to_hold). Only distinct frames are rendered."""
    fps = float(rate)
    anim = st["animation"]
    shown = _apply_case(text, st["case"])
    full = render_text(text, st, width, height)
    fade_n = max(1, min(int(st["fade"] * fps), n_frames // 3)) if anim != "none" else 0
    head: list[tuple[Image.Image, int]] = []
    if anim == "type":
        cps = 16.0
        total = len(shown)
        typed_frames = min(n_frames - fade_n - 1, int(total / cps * fps))
        if typed_frames > 1:
            last = -1
            for f in range(typed_frames):
                c = max(1, int(round((f + 1) / typed_frames * total)))
                if c != last:
                    head.append((render_text(text, st, width, height, chars=c), 1))
                    last = c
                else:
                    head[-1] = (head[-1][0], head[-1][1] + 1)
    elif anim == "pop":
        steps = min(6, max(1, n_frames // 4))
        for f in range(steps):
            k = (f + 1) / steps
            scale = 0.82 + 0.18 * (1 - (1 - k) ** 3) + 0.04 * (1 - abs(2 * k - 1.2))
            head.append((_scaled(full, scale, width, height, alpha=min(1.0, 0.3 + k)), 1))
    # The fades are made one frame at a time as they are written: a long fade at 4K is gigabytes.
    fade_in = fade_n if anim == "fade" else 0
    yield from head
    for f in range(fade_in):
        yield _with_alpha(full, (f + 1) / (fade_n + 1)), 1
    yield full, max(1, n_frames - sum(n for _, n in head) - fade_in - fade_n)
    for f in range(fade_n):
        yield _with_alpha(full, (fade_n - f) / (fade_n + 1)), 1


def _with_alpha(img: Image.Image, k: float) -> Image.Image:
    out = img.copy()
    out.putalpha(img.getchannel("A").point(lambda a: int(a * k)))
    return out


def _scaled(img: Image.Image, scale: float, width: int, height: int, alpha: float) -> Image.Image:
    bbox = img.getbbox()
    if not bbox:
        return img
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    crop = img.crop(bbox)
    crop = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    out.alpha_composite(crop, (int(cx - crop.width / 2), int(cy - crop.height / 2)))
    return _with_alpha(out, alpha)


def render_label(
    text: str,
    style: str | dict,
    out_dir: Path,
    rate: Fraction,
    width: int,
    height: int,
    n_frames: int,
    taste_styles: dict | None = None,
    clear: float = 0.0,
) -> Path:
    """Render one label to `out_dir/label_<hash>.mov` (ProRes 4444 + alpha). Cached by content.
    `clear`: a share of the frame height at the top and bottom that the label must stay out of
    (widescreen bars): a label placed at the top or bottom moves that far inwards."""
    st = resolve_style(style, taste_styles)
    shift = 0
    if clear and st["y"] is None and st["pos"].startswith(("top", "bottom")):
        shift = round(clear * height) * (1 if st["pos"].startswith("top") else -1)
    # The font file that will really be drawn is part of the key: a label made with a fallback
    # because the font was missing must be made again once the font is installed.
    font_file = " ".join(Path(find_font(name) or find_font(None) or "builtin").name for name in _fonts_of(st))
    key = hashlib.sha1(
        json.dumps(
            [text, st, str(rate), width, height, n_frames, font_file, *([shift] if shift else [])], sort_keys=True
        ).encode()
    ).hexdigest()[:12]
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = "".join(ch for ch in text.lower() if ch.isalnum() or ch == " ").strip().replace(" ", "-")[:28] or "label"
    mov = out_dir / f"label_{slug}_{key}.mov"
    png = mov.with_suffix(".png")
    if mov.is_file() and png.is_file():
        return mov
    with tempfile.TemporaryDirectory(prefix="roughcut_label_") as tmp:
        tmpd = Path(tmp)
        lines = []
        fd = 1.0 / float(rate)
        frames = [(_moved(img, shift), hold) for img, hold in _frames(text, st, width, height, n_frames, rate)]
        for i, (img, hold) in enumerate(frames):
            f = tmpd / f"f{i:04d}.png"
            img.save(f, compress_level=1)
            lines += [concat_line(f), f"duration {hold * fd:.6f}"]
        lines.append(concat_line(tmpd / f"f{len(frames) - 1:04d}.png"))
        (tmpd / "list.txt").write_text("\n".join(lines))
        full = max(frames, key=lambda p: p[1])[0]
        # Both files appear under their final names only when complete (the .png last), so a render
        # that was interrupted is never mistaken for a cached label.
        part = mov.with_name(f"{mov.stem}.{os.getpid()}.part.mov")
        try:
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
                    str(tmpd / "list.txt"),
                    "-r",
                    f"{rate.numerator}/{rate.denominator}",
                    "-frames:v",
                    str(n_frames),
                    "-c:v",
                    "prores_ks",
                    "-profile:v",
                    "4444",
                    "-pix_fmt",
                    "yuva444p10le",
                    "-vendor",
                    "apl0",
                    "-qscale:v",
                    "9",
                    str(part),
                ]
            )
            part.replace(mov)
        finally:
            part.unlink(missing_ok=True)
        full.save(tmpd / "full.png")
        shutil.move(str(tmpd / "full.png"), png)
    return mov


def _moved(img: Image.Image, dy: int) -> Image.Image:
    """The picture moved down by `dy` pixels (up when negative)."""
    if not dy:
        return img
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(img, (0, dy))
    return out


def render_all(tl, out_dir: Path, taste_styles: dict | None = None) -> list[str]:
    errors = []
    for ov in tl.overlays:
        try:
            ov.file = render_label(
                ov.text, ov.style, out_dir, tl.rate, tl.width, tl.height, ov.tl_dur, taste_styles, clear=ov.clear
            )
        except (ValueError, RuntimeError, subprocess.SubprocessError) as e:
            errors.append(f'{ov.name} "{ov.text}": {e}')
    return errors


def missing_fonts(tl, taste_styles: dict | None = None) -> list[str]:
    out = []
    for ov in tl.overlays:
        try:
            st = resolve_style(ov.style, taste_styles)
        except ValueError:
            continue
        out += [name for name in _fonts_of(st) if name and not find_font(name)]
    return out
