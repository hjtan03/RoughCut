"""Changing proxy_height makes proxies again on the next ingest; nothing else does."""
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


def _height(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    return int(out.strip())


def test_proxy_is_made_again_when_proxy_height_changes(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(footage / "a.mp4")], check=True)
    root = tmp_path / "ws"
    root.mkdir()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = CliRunner().invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output

    def set_height(h: int):
        toml = root / "roughcut.toml"
        lines = [ln for ln in toml.read_text().splitlines() if not ln.startswith("proxy_height")]
        toml.write_text("\n".join(lines + [f"proxy_height = {h}"]) + "\n")

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    set_height(180)
    rc("new", "trip", str(footage))
    rc("ingest", "trip")
    proxy = next((root / ".cache").glob("*/proxy.mp4"))
    assert _height(proxy) == 180
    made = proxy.stat().st_mtime_ns

    rc("ingest", "trip")
    assert proxy.stat().st_mtime_ns == made            # same setting: the proxy is left alone

    set_height(240)
    rc("ingest", "trip")
    assert _height(proxy) == 240                       # on main: still 180 until --force
    made = proxy.stat().st_mtime_ns
    rc("ingest", "trip")
    assert proxy.stat().st_mtime_ns == made

    # A proxy from before the height was recorded is not made again on a guess; it is taken to match
    # today's setting, and a later change is then noticed.
    note = proxy.with_name("proxy.json")
    note.unlink()
    rc("ingest", "trip")
    assert proxy.stat().st_mtime_ns == made
    assert json.loads(note.read_text()) == {"height": 240}
    set_height(180)
    rc("ingest", "trip")
    assert _height(proxy) == 180
