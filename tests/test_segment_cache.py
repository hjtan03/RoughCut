"""Preview and left-out-reel segments are cached per workspace. The key must cover everything
that ends up in the picture."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _make_clip(path: Path, picture: str = "testsrc2", seconds: float = 4.0) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"{picture}=s=320x180:r=30:d={seconds}",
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


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    runner = CliRunner()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = runner.invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    return root, rc


def _plan(root: Path, project: str, clip: str) -> None:
    plan = {
        "schema": "roughcut.plan/1",
        "title": project,
        "items": [{"clip": clip, "in": 0.0, "out": 1.0, "why": "x", "punch": "none", "snap": False}],
    }
    (root / "projects" / project / "plan.json").write_text(json.dumps(plan))


def _segments(root: Path, kind: str) -> set[str]:
    d = root / ".cache" / kind
    return {f.name for f in d.glob("*.mov")} if d.is_dir() else set()


def test_reel_segment_is_not_shared_between_projects_that_number_the_clip_differently(ws, tmp_path):
    """The reel burns the clip id into the picture. b.mp4 is C002 in one project and C001 in the
    other; serving one project's segment to the other shows the wrong id, and the user then asks
    for the wrong clip back."""
    root, rc = ws
    both, only_b = tmp_path / "both", tmp_path / "only_b"
    both.mkdir()
    only_b.mkdir()
    _make_clip(both / "a.mp4")
    _make_clip(both / "b.mp4", "smptebars")
    (only_b / "b.mp4").symlink_to(both / "b.mp4")  # the very same file, reached from another folder

    rc("new", "one", str(both), "--order", "name")
    rc("ingest", "one")
    _plan(root, "one", "C002")
    rc("build", "one", "--no-preview")
    first = _segments(root, "reel_segments")
    assert first

    rc("new", "two", str(only_b))
    rc("ingest", "two")
    srcs = {
        s["id"]: Path(s["path"]).name for s in json.loads((root / "projects/two/project.json").read_text())["sources"]
    }
    assert srcs == {"C001": "b.mp4"}
    _plan(root, "two", "C001")
    rc("build", "two", "--no-preview")
    assert _segments(root, "reel_segments") - first, "project two reused a reel segment labelled C002"

    # Nothing changed: a rebuild renders nothing new.
    before = _segments(root, "reel_segments")
    rc("build", "two", "--no-preview")
    assert _segments(root, "reel_segments") == before


def test_preview_segment_is_rendered_again_when_the_file_under_it_changes(ws, tmp_path):
    """Without proxies the preview is cut from the source file. Same path, new picture: the old
    segment must not be served."""
    root, rc = ws
    footage = tmp_path / "footage"
    footage.mkdir()
    _make_clip(footage / "a.mp4")
    rc("new", "trip", str(footage))
    rc("ingest", "trip", "--no-proxy")
    _plan(root, "trip", "C001")
    rc("build", "trip", "--no-reel")
    first = _segments(root, "preview_segments")
    assert len(first) == 1

    rc("build", "trip", "--no-reel")
    assert _segments(root, "preview_segments") == first  # unchanged file: cached

    st = (footage / "a.mp4").stat()
    _make_clip(footage / "a.mp4", "smptebars")
    os.utime(footage / "a.mp4", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    rc("ingest", "trip", "--no-proxy")  # a replaced file has to be analysed again before a build
    rc("build", "trip", "--no-reel")
    assert len(_segments(root, "preview_segments") - first) == 1
