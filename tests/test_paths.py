"""Paths with apostrophes, spaces and unicode must survive ffmpeg's concat list."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from roughcut.media import concat_line


def test_concat_line_escapes_the_apostrophe():
    assert concat_line("/v/it's ws/a b.mov") == "file '/v/it'\\''s ws/a b.mov'"
    assert concat_line("/v/東京 trip/é.mov") == "file '/v/東京 trip/é.mov'"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_ffmpeg_concat_reads_segments_under_a_folder_with_an_apostrophe(tmp_path):
    folder = tmp_path / "it's my 東京 trip"
    folder.mkdir()
    segs = []
    for k in range(2):
        seg = folder / f"seg {k}.mov"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=160x90:r=30:d=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(seg),
            ],
            check=True,
        )
        segs.append(seg)
    lst = tmp_path / "list.txt"
    lst.write_text("\n".join(concat_line(p) for p in segs))
    out = tmp_path / "joined.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
        check=True,
    )
    dur = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert float(dur) == pytest.approx(2.0, abs=0.05)
