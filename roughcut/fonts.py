"""Font lookup for labels and contact sheets.

Fonts are found by family/file name in the usual macOS/Linux folders plus any
`font_dirs` from roughcut.toml, so a plan can say `"font": "Playfair Display Italic"`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import cast

from PIL import ImageFont

SYSTEM_DIRS = [
    "~/Library/Fonts",
    "/Library/Fonts",
    "/System/Library/Fonts",
    "/System/Library/Fonts/Supplemental",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "~/.local/share/fonts",
]
FALLBACKS = ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans", "Liberation Sans", "Noto Sans"]
EMOJI_FONTS = ["Apple Color Emoji", "Noto Color Emoji", "Segoe UI Emoji"]
# Fonts that can write what a Latin label font cannot (a dish's name in Japanese, Chinese, Korean,
# Thai…), tried in this order for each character the label's own font has no glyph for.
GLYPH_FALLBACKS = [
    "Hiragino Sans",
    "Hiragino Kaku Gothic ProN",
    "PingFang SC",
    "Apple SD Gothic Neo",
    "Noto Sans CJK JP",
    "Noto Sans CJK SC",
    "Noto Sans CJK KR",
    "Noto Sans JP",
    "Noto Sans SC",
    "Noto Sans KR",
    "Thonburi",
    "Noto Sans Thai",
    "Arial Unicode MS",
    "DejaVu Sans",
]
_EXTRA_DIRS: list[str] = []


def add_font_dirs(dirs: list[str]) -> None:
    for d in dirs:
        if d not in _EXTRA_DIRS:
            _EXTRA_DIRS.append(d)
    _index.cache_clear()
    find_font.cache_clear()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@lru_cache(maxsize=1)
def _index() -> dict[str, str]:
    idx: dict[str, str] = {}
    for d in [*_EXTRA_DIRS, *SYSTEM_DIRS]:
        root = Path(os.path.expanduser(d))
        if not root.is_dir():
            continue
        for dirpath, _, files in os.walk(root):
            for f in files:
                if f.lower().endswith((".ttf", ".otf", ".ttc")):
                    idx.setdefault(_norm(Path(f).stem), str(Path(dirpath, f)))
    return idx


@lru_cache(maxsize=256)
def find_font(name: str | None) -> str | None:
    """Resolve a family name ('Playfair Display Italic') or a path to a font file."""
    if not name:
        for fb in FALLBACKS:
            hit = find_font(fb)
            if hit:
                return hit
        return None
    p = Path(os.path.expanduser(name))
    if p.is_file():
        return str(p)
    if shutil.which("fc-match"):
        try:
            out = subprocess.run(
                ["fc-match", "-f", "%{file}|%{family}", name],
                capture_output=True,
                text=True,
                timeout=5,
                stdin=subprocess.DEVNULL,
            ).stdout
            file, _, fam = out.partition("|")
            if file and _norm(name.split()[0]) in _norm(fam + Path(file).stem):
                return file
        except (OSError, subprocess.TimeoutExpired):
            pass
    key = _norm(name)
    idx = _index()
    if key in idx:
        return idx[key]
    # "Playfair Display Italic" -> PlayfairDisplay-Italic.ttf ; "Fredoka" -> Fredoka[wght].ttf
    candidates = [k for k in idx if k.startswith(key) or key.startswith(k) and len(k) > 4]
    if candidates:
        return idx[min(candidates, key=len)]
    return None


def load_font(name: str | None, size: int, variation: str | None = None) -> ImageFont.FreeTypeFont:
    path = find_font(name) or find_font(None)
    if not path:
        return cast(ImageFont.FreeTypeFont, ImageFont.load_default(size=size))
    font = ImageFont.truetype(path, size=size)
    if variation:
        try:
            font.set_variation_by_name(variation)
        except Exception:  # not a variable font, or no such instance
            pass
    return font


@lru_cache(maxsize=64)
def _probe(path: str) -> tuple[ImageFont.FreeTypeFont, bytes]:
    """A font at a small fixed size, and what it draws for a character it does not have."""
    font = ImageFont.truetype(path, 32)
    return font, bytes(font.getmask("\U0010ffff"))


@lru_cache(maxsize=8192)
def has_glyph(path: str, ch: str) -> bool:
    """Whether the font file can draw `ch` (and not its "no such character" box)."""
    if ch.isspace() or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return True  # nothing to draw, or it rides on the character before it
    try:
        font, missing = _probe(path)
        drawn = bytes(font.getmask(ch))
    except (OSError, ValueError):
        return True  # cannot tell: draw it with the font that was asked for
    return bool(drawn) and any(drawn) and drawn != missing


@lru_cache(maxsize=4096)
def glyph_fallback(ch: str) -> str | None:
    """A font file that can draw `ch`, from GLYPH_FALLBACKS; None if none is installed."""
    for name in GLYPH_FALLBACKS:
        path = find_font(name)
        if path and has_glyph(path, ch):
            return path
    return None


def split_by_font(text: str, path: str | None) -> list[tuple[str, str | None]]:
    """Cut text into runs that one font can draw: (run, font file), where the file is None for the
    label's own font and a fallback's path for characters it lacks. A character no installed font
    has stays with the label's own font."""
    out: list[tuple[str, str | None]] = []
    for ch in text:
        use = None if path is None or has_glyph(path, ch) else glyph_fallback(ch)
        if out and (out[-1][1] == use or unicodedata.category(ch) in ("Mn", "Me", "Cf") or ch.isspace()):
            out[-1] = (out[-1][0] + ch, out[-1][1])
        else:
            out.append((ch, use))
    return out


@lru_cache(maxsize=1)
def emoji_font_path() -> str | None:
    for name in EMOJI_FONTS:
        hit = find_font(name)
        if hit:
            return hit
    return None


_EMOJI_RE = re.compile(
    "(["
    "\U0001f000-\U0001faff"  # pictographs, emoticons, transport, symbols
    "☀-➿"  # misc symbols & dingbats
    "⬀-⯿"
    "\U0001f1e6-\U0001f1ff"  # flags
    "][️‍\U0001f3fb-\U0001f3ff\U0001f000-\U0001faff☀-➿]*)"
)


def split_emoji(text: str) -> list[tuple[str, bool]]:
    """Split text into (run, is_emoji) pieces."""
    out: list[tuple[str, bool]] = []
    pos = 0
    for m in _EMOJI_RE.finditer(text):
        if m.start() > pos:
            out.append((text[pos : m.start()], False))
        out.append((m.group(0), True))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], False))
    return out
