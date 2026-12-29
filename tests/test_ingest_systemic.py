"""A failure that is not about one clip stops ingest once, instead of being reported per clip."""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import analyze, transcribe
from roughcut.cli import main

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _clip(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=2",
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


def _run(ws: Path, *args):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, list(args))
    finally:
        os.chdir(cwd)


@pytest.fixture
def project(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        _clip(footage / name)
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _run(ws, "init", ".").exit_code == 0

    def transcriber(name: str) -> None:
        toml = ws / "roughcut.toml"
        toml.write_text(toml.read_text().replace('transcriber = "auto"', f'transcriber = "{name}"'))

    transcriber("none")
    assert _run(ws, "new", "p", str(footage)).exit_code == 0
    return ws, footage, transcriber


def _touched(ws: Path) -> list[str]:
    cache = ws / ".cache"
    return sorted(p.name for p in cache.rglob("*") if p.is_file()) if cache.is_dir() else []


def test_a_misspelt_transcriber_stops_ingest_before_any_clip(project):
    """`transcriber = "wisper"` used to extract audio and make a proxy for every clip, call each one
    "skipped", write an error note per clip, and end with "Done" and exit code 0."""
    ws, _footage, _transcriber = project
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "none"', 'transcriber = "wisper"'))
    res = _run(ws, "ingest", "p")
    assert res.exit_code == 1
    assert (
        res.output.count("wisper") == 1 and "is not a transcriber. Use one of: auto, mlx, faster-whisper" in res.output
    )
    assert "skipped" not in res.output and "Done" not in res.output
    assert _touched(ws) == []


def test_a_named_backend_that_is_not_installed_is_one_error(project, monkeypatch):
    ws, _footage, _transcriber = project
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "none"', 'transcriber = "faster-whisper"'))
    monkeypatch.setattr(transcribe, "_importable", lambda mod: False)
    res = _run(ws, "ingest", "p")
    assert res.exit_code == 1 and "faster_whisper is not installed" in res.output and "roughcut[whisper]" in res.output
    assert "skipped" not in res.output and _touched(ws) == []


def test_a_full_disk_stops_ingest_with_what_to_do(project, monkeypatch):
    ws, _footage, _transcriber = project
    seen = []

    def no_space(proj, src, force=False):
        seen.append(src.id)
        raise OSError(errno.ENOSPC, "No space left on device", "audio16k.wav")

    monkeypatch.setattr(analyze, "stage_audio", no_space)
    res = _run(ws, "ingest", "p", "--no-proxy")
    assert res.exit_code == 1 and "The disk is full" in res.output and "roughcut clean --cache" in res.output
    assert seen == ["C001"] and "skipped" not in res.output


def test_when_no_clip_could_be_analysed_ingest_fails(project):
    """Clips that really are unreadable are still skipped one by one, but if that was all of them
    the command must not end with "Done. Next: roughcut pack"."""
    ws, footage, _transcriber = project
    for f in footage.iterdir():
        data = f.read_bytes()
        f.write_bytes(data[: len(data) // 3])
    res = _run(ws, "ingest", "p", "--no-proxy")
    assert res.exit_code == 1 and res.output.count("skipped C0") == 3
    assert "None of the 3 clip(s) could be analysed" in res.output and "Done" not in res.output


def test_one_bad_clip_among_good_ones_is_still_only_skipped(project):
    ws, footage, _transcriber = project
    data = (footage / "b.mp4").read_bytes()
    (footage / "b.mp4").write_bytes(data[: len(data) // 3])
    res = _run(ws, "ingest", "p", "--no-proxy")
    assert res.exit_code == 0 and res.output.count("skipped C0") == 1
    assert (
        "1 clip(s) could not be analysed and are left out; the rest are ready." in res.output and "Done" in res.output
    )
