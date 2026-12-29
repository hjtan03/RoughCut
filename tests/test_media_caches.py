"""What media.py remembers between calls, and what it must measure again."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from roughcut import media

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _tone(path: Path, volume_db: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-af",
            f"volume={volume_db}dB",
            "-ar",
            "48000",
            str(path),
        ],
        check=True,
    )


@needs_ffmpeg
def test_true_peak_is_measured_again_when_the_file_under_a_path_changes(tmp_path):
    """The peak was remembered per path, so a file replaced during one run kept the old file's
    peak, and the loudness gain was held back (or let through) by a clip that was no longer there."""
    f = tmp_path / "a.wav"
    _tone(f, -20)
    quiet = media.true_peak(f)
    _tone(f, -3)
    loud = media.true_peak(f)
    assert quiet is not None and loud is not None
    assert loud - quiet == pytest.approx(17, abs=0.5)


def test_the_encoder_list_is_asked_of_ffmpeg_once(monkeypatch):
    """Every proxy and every preview piece asks which encoders exist. That used to start ffmpeg
    each time: hundreds of extra processes on a long build."""
    calls = []

    class Result:
        stdout = " V....D libx264              H.264\n V....D h264_videotoolbox    VideoToolbox H.264\n"

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        return Result()

    monkeypatch.setattr(media, "run", fake_run)
    media.available_encoders.cache_clear()
    try:
        first = media.available_encoders()
        for _ in range(5):
            media.h264_args("auto")
            media.h264_args("libx264")
        assert first == frozenset({"libx264", "h264_videotoolbox"})
        assert len(calls) == 1
    finally:
        media.available_encoders.cache_clear()  # the faked list must not leak into other tests
