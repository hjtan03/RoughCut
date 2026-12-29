"""Decoding choices that cost nothing in quality: the pictures measured are the same ones."""

from __future__ import annotations

import platform
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from roughcut import media, quality, shots

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def test_our_proxies_are_decoded_in_software_and_camera_files_in_hardware(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    assert media.decode_args(Path("/cache/abc/proxy.mp4")) == []
    camera = media.decode_args(Path("/footage/DJI_0001.MP4"))
    assert camera[:2] == ["-hwaccel", "videotoolbox"]
    assert camera[camera.index("-threads") + 1] == "4"  # one thread per core holds 1 GB of 4K frames


def test_other_systems_choose_for_themselves(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    assert media.decode_args(Path("/footage/a.mp4")) == []


def virtual_mac() -> bool:
    """A Mac in a virtual machine, as on GitHub. Its hardware decoder returns other colours than a real
    one (5.8% of the samples, measured with one ffmpeg version on both), so it cannot be the reference."""
    if platform.system() != "Darwin":
        return False
    r = subprocess.run(["sysctl", "-n", "kern.hv_vmm_present"], capture_output=True, text=True)
    return r.stdout.strip() == "1"


@needs_ffmpeg
def test_the_same_picture_gives_the_same_numbers_either_way(tmp_path, monkeypatch):
    clip = tmp_path / media.PROXY
    # Longer than one 512-frame read, with a cut in it, so the reads join without a seam.
    src = "testsrc2=s=960x540:r=30:d=12[a];mandelbrot=s=960x540:r=30[b];[b]trim=duration=12[c];[a][c]concat=n=2:v=1"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-filter_complex", src, "-c:v", "libx264", "-preset", "ultrafast"]
        + ["-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )
    runs = []
    for args in ([], media.hw_decode()):
        for m in (shots, quality):
            monkeypatch.setattr(m, "decode_args", lambda path, a=args: a)
        runs.append((shots.decode_stats(clip, Fraction(30)), quality.measure(clip)))
    (cuts, q), (cuts_hw, q_hw) = runs
    for c in (cuts, cuts_hw):
        assert len(c.luma) == pytest.approx(720, abs=2)
        assert int(np.argmax(c.hist)) == 360 and np.count_nonzero(c.hist > 0.5) == 1
    if virtual_mac():
        return
    for name in ("luma", "diff", "hist", "skip", "gskip"):
        np.testing.assert_array_equal(getattr(cuts, name), getattr(cuts_hw, name))
    for name in ("sharp", "bad", "dx", "dy", "sure"):
        np.testing.assert_array_equal(getattr(q, name), getattr(q_hw, name))


def test_label_inputs_get_one_decoder_thread_each(monkeypatch, tmp_path):
    """Every label is an input of one command: with a thread per core each, 16 labels held 3 GB."""
    from roughcut import deliver
    from roughcut.build import OverlayCue, Timeline

    cues = [OverlayCue(n, f"label {n}", {}, 30 * n, 30, file=tmp_path / f"{n}.mov") for n in range(3)]
    tl = Timeline("t", Fraction(30), 1920, 1080, overlays=cues)
    ran: list[list[str]] = []
    monkeypatch.setattr(deliver, "run", ran.append)
    deliver._composite(tl, tmp_path / "base.mov", tmp_path / "out.mp4", 960, 540, "auto")
    for cue in cues:
        at = ran[0].index(str(cue.file))
        assert ran[0][at - 5 : at - 3] == ["-threads", "1"]
    assert "libx264" in ran[0]  # spread over the cores; the hardware encoder takes frames one by one
