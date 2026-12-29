"""One unreadable clip must not take down the project: ingest skips it with a one-line reason,
the other clips are analysed, and pack / draft / build keep working."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.analyze import one_line
from roughcut.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _clip(path: Path, seconds: float = 2.0) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=s=320x180:r=30:d={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=f=300:d={seconds}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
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
    if ok:
        assert res.exit_code == 0, res.output
    return res.output


def test_one_line_takes_the_reason_from_a_long_ffmpeg_dump():
    err = RuntimeError("ffmpeg failed (183): [mov @ 0x1] lots of noise\n\n[in#0] moov atom not found\n")
    assert one_line(err) == "[in#0] moov atom not found"
    assert len(one_line(RuntimeError("x" * 500))) == 160


def test_bad_clip_is_skipped_and_the_rest_is_usable(tmp_path):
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
    good = (footage / "b.mp4").read_bytes()
    (footage / "b.mp4").write_bytes(good[: len(good) // 3])  # truncated after `new` probed it

    out = _rc(ws, "ingest", "p")
    bad = ids["b.mp4"]
    skipped = [ln for ln in out.splitlines() if ln.startswith(f"skipped {bad}")]
    assert len(skipped) == 1 and "b.mp4" in skipped[0] and "Traceback" not in out
    assert "1 clip(s) could not be analysed" in out

    footage_md = _rc(ws, "pack", "p") and (proj / "analysis" / "footage.md").read_text()
    assert f"## {bad} — b.mp4 (NOT ANALYSED:" in footage_md
    for name in ("a.mp4", "c.mp4"):
        assert f"## {ids[name]} — {name}\n" in footage_md  # the clips after the bad one were analysed

    _rc(ws, "draft", "p")
    plan = json.loads((proj / "plan.json").read_text())
    assert bad not in {it.get("clip") for it in plan["items"]}

    plan["items"] = [{"clip": bad, "in": 0.2, "out": 1.5, "why": "the broken one"}]
    (proj / "plan.json").write_text(json.dumps(plan))
    res = _rc(ws, "check", "p", ok=False)
    assert "could not be analysed" in res and "Traceback" not in res

    # Put the file back: the next ingest picks it up and the note goes away.
    (footage / "b.mp4").write_bytes(good)
    assert "skipped" not in _rc(ws, "ingest", "p")
    _rc(ws, "pack", "p")
    assert f"## {bad} — b.mp4\n" in (proj / "analysis" / "footage.md").read_text()
