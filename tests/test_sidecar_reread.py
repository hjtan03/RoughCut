"""A sidecar transcript added or edited after the first ingest is read on the next ingest."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import analyze, media
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _words(root: Path) -> list[str]:
    proj = Project.load(Workspace.find(root), "trip")
    return [w.text for w in analyze.load_analysis(proj, proj.sources[0]).words]


def test_sidecar_added_then_edited_then_removed(tmp_path, monkeypatch):
    footage = tmp_path / "footage"
    footage.mkdir()
    clip = footage / "a.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=30:d=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300:duration=4",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(clip),
        ],
        check=True,
    )
    sidecar = clip.with_name(clip.name + ".words.json")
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

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    rc("new", "trip", str(footage))
    rc("ingest", "trip")
    assert _words(root) == []  # no sidecar yet

    # From here on nothing but the transcript may be redone: no new proxy, no new cut detection.
    def no_picture_work(*a, **k):
        raise AssertionError("picture work was redone")

    monkeypatch.setattr(media, "make_proxy", no_picture_work)
    monkeypatch.setattr(analyze.shots_mod, "analyze_picture", no_picture_work)

    sidecar.write_text(json.dumps({"words": [[0.5, 0.9, "hello", 0.99], [1.0, 1.4, "there", 0.99]]}))
    rc("ingest", "trip")
    assert _words(root) == ["hello", "there"]  # added later: read

    sidecar.write_text(json.dumps({"words": [[0.5, 0.9, "hello", 0.99], [1.0, 1.4, "world", 0.99]]}))
    st = sidecar.stat()
    os.utime(sidecar, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    rc("ingest", "trip")
    assert _words(root) == ["hello", "world"]  # edited: read again

    reads = []
    real = analyze.tr.transcribe
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: (reads.append(1), real(*a, **k))[1])
    rc("ingest", "trip")
    assert _words(root) == ["hello", "world"] and not reads  # untouched: served from the cache

    sidecar.unlink()
    rc("ingest", "trip")
    assert _words(root) == []  # removed: its words go too
