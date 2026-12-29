"""Font lookup for labels and contact sheets.

Fonts are found by family/file name in the usual macOS/Linux folders plus any
`font_dirs` from roughcut.toml, so a plan can say `"font": "Playfair Display Italic"`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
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
