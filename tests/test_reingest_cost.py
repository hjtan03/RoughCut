"""An ingest with nothing to do does not read every clip's audio again."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import analyze, audio, loudness, media
from roughcut.cli import main

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    footage = tmp_path / "footage"
    footage.mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=30:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(footage / "a.mp4"),
        ],
        check=True,
    )
    root = tmp_path / "ws"
    root.mkdir()

    def rc(*args) -> str:
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = CliRunner().invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    rc("new", "p", str(footage))
    rc("ingest", "p", "--no-proxy")

    calls: list[str] = []
    for mod, name in ((media, "true_peak"), (audio, "find_hums"), (loudness, "speech_lufs")):
        real = getattr(mod, name)
        monkeypatch.setattr(mod, name, lambda *a, _real=real, _name=name, **k: (calls.append(_name), _real(*a, **k))[1])
    return root, rc, calls, next((root / ".cache").glob("*/analysis.json"))


def test_a_second_ingest_measures_nothing_and_leaves_the_analysis_alone(ws):
    """Every re-run measured each clip's true peak (a pass over the original file), its hums and its
    loudness again and rewrote analysis.json: about 5 s per 10 minutes of footage for "already done"."""
    _root, rc, calls, analysis = ws
    before = analysis.stat().st_mtime_ns
    out = rc("ingest", "p", "--no-proxy")
    assert "0 analysed, 1 already done" in out
    assert calls == [] and analysis.stat().st_mtime_ns == before


def test_an_analysis_from_before_a_measurement_existed_is_completed(ws):
    _root, rc, calls, analysis = ws
    d = json.loads(analysis.read_text())
    del d["true_peak"]
    analysis.write_text(json.dumps(d))
    rc("ingest", "p", "--no-proxy")
    assert "true_peak" in calls and "true_peak" in json.loads(analysis.read_text())


def test_a_part_written_after_the_analysis_is_taken_in(ws):
    """Word times re-fitted, audio extracted again: the part is newer than analysis.json."""
    _root, rc, calls, analysis = ws
    npz = analysis.with_name("audio.npz")
    later = analysis.stat().st_mtime_ns + 5_000_000_000
    os.utime(npz, ns=(later, later))
    rc("ingest", "p", "--no-proxy")
    assert "find_hums" in calls and analysis.stat().st_mtime_ns > later - 5_000_000_000


def test_force_still_measures_everything(ws):
    _root, rc, calls, _analysis = ws
    rc("ingest", "p", "--no-proxy", "--force")
    assert {"true_peak", "find_hums"} <= set(calls)
