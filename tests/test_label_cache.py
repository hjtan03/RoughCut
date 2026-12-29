"""The label cache: a label is made again when the font that draws it changes, and a render that
was interrupted is never taken for a finished one."""

from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from roughcut import fonts, overlays

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")

RATE = Fraction(30)


def _render(out: Path) -> Path:
    return overlays.render_label("Tokyo", {"font": "Some Font That Is Not Installed"}, out, RATE, 320, 180, 15)


def _frames(mov: Path) -> int:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_frames",
            "-of",
            "csv=p=0",
            str(mov),
        ],
        capture_output=True,
        text=True,
    )
    return int(out.stdout.strip() or 0)


def test_label_is_made_again_once_its_font_is_installed(tmp_path, monkeypatch):
    files = sorted(set(fonts._index().values()))
    if len(files) < 2:
        pytest.skip("needs two font files on this machine")
    fallback, wanted = files[0], files[1]
    real = fonts.find_font.__wrapped__
    installed = {"yes": False}

    def find(name):
        if name == "Some Font That Is Not Installed":
            return wanted if installed["yes"] else None
        if name is None:
            return fallback
        return real(name)

    monkeypatch.setattr(fonts, "find_font", find)
    monkeypatch.setattr(overlays, "find_font", find)

    with_fallback = _render(tmp_path)
    assert _render(tmp_path) == with_fallback  # nothing changed: cached
    installed["yes"] = True
    with_font = _render(tmp_path)
    assert with_font != with_fallback and with_font.is_file()  # on main: the fallback render again
    assert with_fallback.is_file()  # older timelines still point at it


def test_interrupted_render_is_not_taken_for_a_cached_label(tmp_path, monkeypatch):
    real_run = overlays.run

    def dies(cmd, *a, **k):
        Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x14ftypqt  half a file")
        raise KeyboardInterrupt

    monkeypatch.setattr(overlays, "run", dies)
    with pytest.raises(KeyboardInterrupt):
        _render(tmp_path)
    assert list(tmp_path.iterdir()) == []  # nothing under a final name, no leftovers

    monkeypatch.setattr(overlays, "run", real_run)
    mov = _render(tmp_path)
    assert _frames(mov) == 15  # on main: the half-written file, 0 frames
    assert mov.with_suffix(".png").is_file()
    assert not list(tmp_path.glob("*.part.mov"))
