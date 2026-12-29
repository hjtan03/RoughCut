"""A source file replaced on disk (same path, new content) is analysed again, never served from
the analysis of the old file."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project, changed_on_disk

from .conftest import media_info

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _make_clip(path: Path, seconds: float, word: str) -> None:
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
            f"sine=frequency=300:duration={seconds}",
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
    path.with_name(path.name + ".words.json").write_text(json.dumps({"words": [[0.2, 0.8, word, 0.99]]}))


@pytest.fixture
def ws(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    _make_clip(footage / "a.mp4", 6.0, "old")
    root = tmp_path / "ws"
    root.mkdir()
    runner = CliRunner()

    def rc(*args, ok=True):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = runner.invoke(main, list(args))
        finally:
            os.chdir(cwd)
        assert "Traceback" not in res.output, res.output
        if ok:
            assert res.exit_code == 0, res.output
        else:
            assert res.exit_code != 0, res.output
        return res.output

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    rc("new", "trip", str(footage))
    rc("ingest", "trip")
    return root, footage, rc


def _replace(footage: Path) -> None:
    before = (footage / "a.mp4").stat()
    _make_clip(footage / "a.mp4", 3.0, "new")
    # Make sure the modified time moves even on a disk with coarse timestamps.
    os.utime(footage / "a.mp4", (before.st_atime + 5, before.st_mtime + 5))


def _load(root: Path) -> Project:
    return Project.load(Workspace.find(root), "trip")


def test_replaced_file_is_analysed_again_under_the_same_id(ws, caplog):
    from roughcut.analyze import load_analysis

    root, footage, rc = ws
    proj = _load(root)
    old_key = proj.sources[0].key
    assert load_analysis(proj, proj.sources[0]).duration == pytest.approx(6.0, abs=0.2)

    _replace(footage)
    rc("ingest", "trip")
    assert "C001 (a.mp4) was replaced on disk" in caplog.text

    proj = _load(root)
    src = proj.sources[0]
    assert [s.id for s in proj.sources] == ["C001"] and not src.changed
    assert src.info.duration == pytest.approx(3.0, abs=0.2)
    assert src.key != old_key
    a = load_analysis(proj, src)
    assert a.duration == pytest.approx(3.0, abs=0.2)
    assert [w.text for w in a.words] == ["new"]


def test_pack_and_build_refuse_stale_analysis_in_one_line(ws):
    root, footage, rc = ws
    plan = {"schema": "roughcut.plan/1", "title": "t", "items": [{"clip": "C001", "in": 4.0, "out": 5.5, "why": "x"}]}
    (root / "projects" / "trip" / "plan.json").write_text(json.dumps(plan))
    _replace(footage)
    for cmd in ("pack", "build"):
        out = rc(cmd, "trip", ok=False)
        assert "C001" in out and "replaced on disk" in out and "roughcut ingest trip" in out, out


def test_changed_on_disk_compares_size_and_time(tmp_path):
    f = tmp_path / "a.mov"
    f.write_bytes(b"12345")
    st = f.stat()
    info = media_info(path=str(f))
    info.size, info.mtime = st.st_size, st.st_mtime
    assert not changed_on_disk(info)
    os.utime(f, (st.st_atime, st.st_mtime + 0.4 if int(st.st_mtime + 0.4) == int(st.st_mtime) else st.st_mtime))
    assert not changed_on_disk(info)  # same second: the cache key is the same too
    os.utime(f, (st.st_atime, st.st_mtime + 2))
    assert changed_on_disk(info)
    os.utime(f, (st.st_atime, st.st_mtime))
    f.write_bytes(b"123456")
    os.utime(f, (st.st_atime, st.st_mtime))
    assert changed_on_disk(info)  # same time, other size
    f.unlink()
    assert not changed_on_disk(info)  # gone is "missing", not "changed"
