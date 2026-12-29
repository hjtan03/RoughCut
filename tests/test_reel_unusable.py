"""A clip that cannot be read is left out of the left-out reel too, and the build says so."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.cli import main

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _clip(path: Path, seconds: float = 4.0, picture: str = "testsrc2") -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"{picture}=size=320x180:rate=30:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=330:duration={seconds}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )


def _rc(ws: Path, *args, ok: bool = True) -> str:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, list(args), catch_exceptions=False)
    finally:
        os.chdir(cwd)
    assert (res.exit_code == 0) == ok, res.output
    return res.output


def _project(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    footage = tmp_path / "footage"
    footage.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        _clip(footage / name)
    ws = tmp_path / "ws"
    ws.mkdir()
    _rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    _rc(ws, "new", "p", str(footage))
    proj = ws / "projects" / "p"
    ids = {Path(s["path"]).name: s["id"] for s in json.loads((proj / "project.json").read_text())["sources"]}
    return ws, footage, ids


def _plan(ws: Path, clip: str) -> None:
    plan = {"schema": "roughcut.plan/1", "title": "p", "items": [{"clip": clip, "in": 0.5, "out": 2.0, "why": "x"}]}
    (ws / "projects" / "p" / "plan.json").write_text(json.dumps(plan))


def _seconds(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return float(out)


def test_a_clip_ingest_skipped_does_not_break_the_build(tmp_path):
    """Ingest skipped the cut-off file and said the rest was ready, but a plain build then tried to
    put the whole unreadable file into the left-out reel and died on an ffmpeg dump."""
    ws, footage, ids = _project(tmp_path)
    whole = (footage / "b.mp4").read_bytes()
    (footage / "b.mp4").write_bytes(whole[: len(whole) // 3])
    assert f"skipped {ids['b.mp4']}" in _rc(ws, "ingest", "p", "--no-proxy")
    _plan(ws, ids["a.mp4"])

    _rc(ws, "build", "p", "--no-preview")
    out = ws / "projects" / "p" / "out" / "v1"
    report = (out / "report.md").read_text()
    bad = ids["b.mp4"]
    assert "## Not in the edit or the reel" in report and f"- {bad} (b.mp4): could not be analysed" in report
    not_used = report.split("## Not used")[1].split("## ")[0]
    assert bad not in not_used and ids["c.mp4"] in not_used
    # a: 0–0.5 and 2–4 are long enough to show; c: all 4 s. Nothing of b.
    assert _seconds(out / "p_left_out.mp4") == pytest.approx(2.0 + 4.0, abs=0.3)
    assert (ws / "projects" / "p" / "out" / "LATEST").read_text().strip() == "v1"


def test_a_clip_replaced_and_not_analysed_since_is_left_out_with_a_warning(tmp_path, caplog):
    """The reel and the "Not used" list showed the old file (old length, from the old cache) for a
    clip that had been replaced on disk, with no word that anything was stale."""
    ws, footage, ids = _project(tmp_path)
    _rc(ws, "ingest", "p", "--no-proxy")
    before = (footage / "b.mp4").stat()
    _clip(footage / "b.mp4", 9.0, "smptebars")
    os.utime(footage / "b.mp4", (before.st_atime + 5, before.st_mtime + 5))
    _plan(ws, ids["a.mp4"])

    with caplog.at_level("WARNING", logger="roughcut"):
        _rc(ws, "build", "p", "--no-preview")
    changed = ids["b.mp4"]
    assert any(changed in r.getMessage() and "replaced on disk" in r.getMessage() for r in caplog.records)
    out = ws / "projects" / "p" / "out" / "v1"
    report = (out / "report.md").read_text()
    assert f"- {changed} (b.mp4): replaced on disk since it was analysed; run `roughcut ingest p`" in report
    assert changed not in report.split("## Not used")[1].split("## ")[0]
    assert _seconds(out / "p_left_out.mp4") == pytest.approx(6.0, abs=0.3)

    _rc(ws, "ingest", "p", "--no-proxy")  # analysed again: the new 9 s are offered
    _rc(ws, "build", "p", "--no-preview")
    report = (ws / "projects" / "p" / "out" / "v2" / "report.md").read_text()
    assert "## Not in the edit or the reel" not in report and f"- {changed} 0.0–9.0s" in report
