"""A clip is as long as its picture, not as long as its longest stream."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from roughcut import media

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _clip(path: Path, video_s: float, audio_s: float | None) -> Path:
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30000/1001:d={video_s}"]
    if audio_s:
        cmd += ["-f", "lavfi", "-i", f"sine=f=300:d={audio_s}", "-c:a", "aac"]
    subprocess.run(cmd + ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _video_frames(path: Path) -> int:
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
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    return int(out.stdout.strip().strip(","))


@pytest.mark.parametrize("ext", ["mp4", "mov", "mkv"])
@pytest.mark.parametrize("extra", [0.012, 0.3, 2.0], ids=["half-a-frame", "9-frames", "2-seconds"])
def test_audio_that_outlasts_the_video_does_not_lengthen_the_clip(tmp_path, ext, extra):
    path = _clip(tmp_path / f"a.{ext}", 4.0, 4.0 + extra)
    info = media.probe(path)
    frames = _video_frames(path)
    assert frames == 120
    # Every frame the clip's length promises exists (this is how the build and the FCPXML count them).
    assert int(round(info.duration * float(info.fps))) == frames
    assert int(info.duration * float(info.fps) + 1e-6) == frames
    assert info.has_audio


def test_video_only_and_shorter_audio(tmp_path):
    assert media.probe(_clip(tmp_path / "v.mp4", 3.0, None)).duration == pytest.approx(3.003, abs=0.002)
    # Audio shorter than the picture: still the picture's length.
    assert media.probe(_clip(tmp_path / "s.mp4", 3.0, 1.0)).duration == pytest.approx(3.003, abs=0.002)


def test_audio_only_file_keeps_its_own_length(tmp_path):
    path = tmp_path / "a.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=300:d=2.5", str(path)], check=True)
    assert media.probe(path).duration == pytest.approx(2.5, abs=0.01)


def test_matroska_duration_tag():
    assert media._stream_duration({"tags": {"DURATION": "00:01:04.004000000"}}) == pytest.approx(64.004)
    assert media._stream_duration({"duration": "4.5"}) == 4.5
    assert media._stream_duration({"duration": "N/A", "tags": {"DURATION": "junk"}}) is None
    assert media._stream_duration({}) is None
