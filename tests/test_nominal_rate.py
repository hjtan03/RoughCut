"""Nominal frame rate from ffprobe's two numbers, and camera cuts timed on the clip's real grid."""

from __future__ import annotations

import shutil
import subprocess
from fractions import Fraction as F

import pytest

from roughcut import media, shots

NTSC30, NTSC60, NTSC24 = F(30000, 1001), F(60000, 1001), F(24000, 1001)


@pytest.mark.parametrize(
    "r, avg, rate, variable",
    [
        # Constant frame rate: both numbers agree.
        (NTSC30, NTSC30, NTSC30, False),
        (F(30), F(30), F(30), False),
        (NTSC60, NTSC60, NTSC60, False),
        (NTSC24, NTSC24, NTSC24, False),
        (F(25), F(25), F(25), False),
        # Phone: 30 fps grid with a few frames missing. The average is nearer 29.97 but the clip is 30.
        (F(30), F(2998, 100), F(30), False),
        (F(30), F(2994, 100), F(30), False),
        (F(30), F(2999, 100), F(30), False),
        (F(60), F(5996, 100), F(60), False),
        (F(24), F(2399, 100), F(24), False),
        # Phone in low light: far off the grid rate, still a 30 fps clip, flagged variable.
        (F(30), F(295, 10), F(30), True),
        (F(30), F(27), F(30), True),
        # Average is exactly a standard rate: trust it over a coarser grid value.
        (F(30), NTSC30, NTSC30, False),
        (F(60), NTSC60, NTSC60, False),
        # "Grid" that is really a container timescale: ignore it.
        (F(600), NTSC30, NTSC30, True),
        (F(90000), F(25), F(25), True),
        (F(90000), F(2998, 100), NTSC30, True),
        (F(120), F(30), F(30), True),
        # One number missing.
        (None, F(24), F(24), False),
        (F(50), None, F(50), False),
        (None, None, F(25), False),
    ],
)
def test_nominal_rate(r, avg, rate, variable):
    got, measured, is_variable = media.nominal_rate(r, avg)
    assert got == rate
    assert is_variable is variable
    assert measured == pytest.approx(float(avg or r or 25))


@pytest.fixture(scope="module")
def phone_clip(tmp_path_factory):
    """100 s on a 30 fps grid with every 1000th frame missing (average 29.98), camera cut at 90.0 s."""
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    path = tmp_path_factory.mktemp("vfr") / "phone.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=30:d=90",
            "-f",
            "lavfi",
            "-i",
            "smptebars=s=320x180:r=30:d=10",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1,select='mod(n+1\\,1000)'[v]",
            "-map",
            "[v]",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


def test_phone_clip_probes_as_30(phone_clip):
    info = media.probe(phone_clip)
    assert info.rate_measured == pytest.approx(29.98, abs=0.005)  # the case that used to snap to 29.97
    assert info.rate == "30/1"


def test_cut_time_does_not_drift_on_a_clip_with_missing_frames(phone_clip):
    info = media.probe(phone_clip)
    found, _ = shots.analyze_picture(phone_clip, info.fps, info.duration, 0.55)
    assert [s.start for s in found] == pytest.approx([0.0, 90.0], abs=1e-6)


def test_cut_time_is_right_even_when_counted_at_another_rate(phone_clip):
    """Frame number / rate must be the real time of the frame whatever grid the file is on. Counted
    at 29.97 this clip used to put its 90.00 s cut at 90.09 s (three frames late, growing with length)."""
    info = media.probe(phone_clip)
    for rate in (NTSC30, F(25), F(60)):
        found, stats = shots.analyze_picture(phone_clip, rate, info.duration, 0.55)
        assert len(found) == 2, rate
        assert found[1].start == pytest.approx(90.0, abs=0.51 / float(rate)), rate
        assert len(stats.luma) == pytest.approx(info.duration * float(rate), abs=2), rate
