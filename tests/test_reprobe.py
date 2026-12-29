"""Fixes to how a clip is read reach projects that were made before them."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import media
from roughcut.cli import main

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _rc(ws: Path, *args) -> str:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, list(args), catch_exceptions=False)
    finally:
        os.chdir(cwd)
    assert res.exit_code == 0, res.output
    return res.output


def _project_from_before(tmp_path: Path) -> tuple[Path, Path]:
    """A clip whose sound (4.6 s) outlasts its picture (4.0 s), in a project whose project.json
    says what 2.0.0 would have read: the container's length, and no probe version."""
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
            "testsrc2=size=320x180:rate=30:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=4.6",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(footage / "a.mp4"),
        ],
        check=True,
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    _rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    _rc(ws, "new", "p", str(footage))
    pj = ws / "projects" / "p" / "project.json"
    data = json.loads(pj.read_text())
    info = data["sources"][0]["info"]
    assert info["duration"] == pytest.approx(4.0, abs=0.02) and info["probe_version"] == media.PROBE_VERSION
    info["duration"] = 4.6
    del info["probe_version"]
    pj.write_text(json.dumps(data))
    return ws, pj


def test_ingest_reads_a_clip_again_when_its_facts_are_from_an_older_version(tmp_path, caplog):
    """A project made with 2.0.0 kept the container's length for good: `ingest --force` analysed
    everything again but never looked at the file's length or frame rate again, so a piece that ran
    to the end of the clip still asked for frames that are not there."""
    ws, pj = _project_from_before(tmp_path)
    plan = {
        "schema": "roughcut.plan/1",
        "title": "p",
        "items": [{"clip": "C001", "in": 2.0, "out": 4.6, "why": "to the end"}],
    }
    (ws / "projects" / "p" / "plan.json").write_text(json.dumps(plan))

    with caplog.at_level("WARNING", logger="roughcut"):
        _rc(ws, "ingest", "p", "--no-proxy")
    assert any("C001" in r.getMessage() and "length 4.600 s, now 4.0" in r.getMessage() for r in caplog.records)
    src = json.loads(pj.read_text())["sources"][0]
    assert src["id"] == "C001" and src["info"]["probe_version"] == media.PROBE_VERSION
    assert src["info"]["duration"] == pytest.approx(4.0, abs=0.02)
    caches = [p for p in (ws / ".cache").iterdir() if (p / "analysis.json").is_file()]
    assert len(caches) == 1  # same file, same cache: nothing analysed twice
    analysis = json.loads((caches[0] / "analysis.json").read_text())
    assert analysis["duration"] == pytest.approx(4.0, abs=0.02)
    assert max(s[1] for s in analysis["shots"]) <= analysis["duration"] + 1e-6

    _rc(ws, "build", "p", "--no-preview", "--no-reel")
    stats = json.loads((ws / "projects" / "p" / "out" / "v1" / "timeline.json").read_text())
    assert stats["duration"] == pytest.approx(2.0, abs=0.04)  # 2.0 s to the last frame of picture, not 2.6

    caplog.clear()
    with caplog.at_level("WARNING", logger="roughcut"):
        _rc(ws, "ingest", "p", "--no-proxy")  # second time: nothing to read again
    assert not any("read again" in r.getMessage() for r in caplog.records)


def test_check_says_when_a_project_needs_that_ingest(tmp_path):
    ws, _pj = _project_from_before(tmp_path)
    _rc(ws, "ingest", "p", "--no-proxy")  # brings it up to date…
    pj = ws / "projects" / "p" / "project.json"
    data = json.loads(pj.read_text())
    del data["sources"][0]["info"]["probe_version"]  # …and this is the same project as 2.0.0 left it
    pj.write_text(json.dumps(data))
    plan = {"schema": "roughcut.plan/1", "title": "p", "items": [{"clip": "C001", "in": 1.0, "out": 3.0, "why": "x"}]}
    (ws / "projects" / "p" / "plan.json").write_text(json.dumps(plan))
    out = _rc(ws, "check", "p")
    assert "1 clip(s) were last read by an older RoughCut (C001): run `roughcut ingest p` once" in out
