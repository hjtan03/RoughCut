"""Cache files: an interrupted write never leaves a broken file, a broken file counts as missing,
and a transcript survives a run that stopped before its clip was finished."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner

from roughcut import analyze, cachefile
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project


# ---------------------------------------------------------------- writes are all-or-nothing

def test_interrupted_npz_write_keeps_the_old_file(tmp_path, monkeypatch):
    f = tmp_path / "audio.npz"
    cachefile.write_npz(f, a=np.arange(5))

    def dies_halfway(fileobj, **arrays):
        fileobj.write(b"PK\x03\x04 half a zip")
        raise KeyboardInterrupt
    monkeypatch.setattr(cachefile.np, "savez_compressed", dies_halfway)
    with pytest.raises(KeyboardInterrupt):
        cachefile.write_npz(f, a=np.arange(99))
    assert list(np.load(f)["a"]) == [0, 1, 2, 3, 4]            # still the complete old file
    assert [p.name for p in tmp_path.iterdir()] == ["audio.npz"]  # and no leftovers


def test_interrupted_text_write_keeps_the_old_file(tmp_path, monkeypatch):
    f = tmp_path / "analysis.json"
    cachefile.write_json(f, {"v": 1})

    def dies(self, text, *a, **k):
        with open(self, "w") as fh:
            fh.write(text[: len(text) // 2])
        raise KeyboardInterrupt
    monkeypatch.setattr(Path, "write_text", dies)
    with pytest.raises(KeyboardInterrupt):
        cachefile.write_json(f, {"v": 2, "long": "x" * 100})
    monkeypatch.undo()
    assert cachefile.read_json(f) == {"v": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["analysis.json"]


def test_npz_keeps_its_name(tmp_path):
    cachefile.write_npz(tmp_path / "picture.npz", a=np.zeros(3))
    assert [p.name for p in tmp_path.iterdir()] == ["picture.npz"]


@pytest.mark.parametrize("content", [b"", b"{\"version\": 4, \"dur", b"\x00\xff\x00", b"[1, 2"])
def test_damaged_json_reads_as_missing(tmp_path, content):
    f = tmp_path / "x.json"
    f.write_bytes(content)
    assert cachefile.read_json(f) is None
    assert cachefile.read_json(tmp_path / "nope.json") is None


# ---------------------------------------------------------------- end to end

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@pytest.fixture
def ws(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    clip = footage / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4",
                    "-f", "lavfi", "-i", "sine=f=300:d=4", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True)
    clip.with_name("a.mp4.words.json").write_text(json.dumps({"words": [[0.5, 0.9, "hello", 0.99]]}))
    root = tmp_path / "ws"
    root.mkdir()

    def rc(*args, ok=True):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = CliRunner().invoke(main, list(args))
        finally:
            os.chdir(cwd)
        assert "Traceback" not in res.output, res.output
        assert not res.exception or isinstance(res.exception, SystemExit), repr(res.exception)
        assert (res.exit_code == 0) is ok, res.output
        return res.output

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    rc("new", "trip", str(footage))
    return root, rc


def _project(root: Path) -> Project:
    return Project.load(Workspace.find(root), "trip")


def _cache(root: Path) -> Path:
    proj = _project(root)
    return proj.cache_dir(proj.sources[0])


@needs_ffmpeg
def test_transcript_survives_a_run_that_failed_after_transcribing(ws, monkeypatch):
    root, rc = ws
    calls = []
    real = analyze.tr.transcribe
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: (calls.append(1), real(*a, **k))[1])

    def broken(*a, **k):
        raise RuntimeError("picture stage blew up")
    monkeypatch.setattr(analyze.shots_mod, "analyze_picture", broken)
    out = rc("ingest", "trip", ok=False)                           # the only clip failed: nothing is ready
    assert "skipped C001" in out and "picture stage blew up" in out
    assert calls == [1]
    assert not (_cache(root) / "analysis.json").exists()          # the clip was never finished

    monkeypatch.undo()
    calls2 = []
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: (calls2.append(1), real(*a, **k))[1])
    rc("ingest", "trip")
    assert calls2 == []                                            # not transcribed a second time
    proj = _project(root)
    assert [w.text for w in analyze.load_analysis(proj, proj.sources[0]).words] == ["hello"]

    rc("ingest", "trip")                                           # and a third run does nothing at all
    assert calls2 == []


@needs_ffmpeg
def test_transcript_made_with_other_settings_is_not_kept(ws, monkeypatch):
    root, rc = ws

    def broken(*a, **k):
        raise RuntimeError("stop here")
    monkeypatch.setattr(analyze.shots_mod, "analyze_picture", broken)
    rc("ingest", "trip", ok=False)
    monkeypatch.undo()
    t = _cache(root) / "transcript.json"
    d = json.loads(t.read_text())
    assert d["params"]["transcriber"] == "sidecar"
    d["params"]["model"] = "some-other-model"
    t.write_text(json.dumps(d))
    calls = []
    real = analyze.tr.transcribe
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    rc("ingest", "trip")
    assert calls == [1]


@needs_ffmpeg
def test_transcript_from_a_stopped_run_with_other_settings_is_redone_when_the_setting_goes_back(ws, monkeypatch):
    """Language set wrong, ingest stopped after the clip was transcribed, language put back: the
    clip's analysis.json still named the old setting, which matched again, so the transcript made in
    the wrong language was taken as current and never redone."""
    root, rc = ws
    rc("ingest", "trip")                                           # finished once with the default language
    toml = root / "roughcut.toml"
    right = toml.read_text()
    toml.write_text(right + '\nwhisper_language = "ja"\n')

    def stopped(*a, **k):
        raise RuntimeError("stopped after transcribing")
    monkeypatch.setattr(analyze, "finalize", stopped)
    cwd = os.getcwd()
    os.chdir(root)
    try:                                                           # whether a run that finished no clip
        res = CliRunner().invoke(main, ["ingest", "trip"])         # exits 0 or 1 is not this test's business
    finally:
        os.chdir(cwd)
    assert "skipped C001" in res.output
    monkeypatch.undo()
    t = _cache(root) / "transcript.json"
    assert json.loads(t.read_text())["params"]["lang"] == "ja"     # what the stopped run left behind

    toml.write_text(right)
    calls = []
    real = analyze.tr.transcribe
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    rc("ingest", "trip")
    assert calls == [1]
    assert json.loads(t.read_text())["params"]["lang"] != "ja"
    rc("ingest", "trip")                                           # and now it is settled
    assert calls == [1]


@needs_ffmpeg
def test_a_transcript_from_before_params_were_stored_is_still_kept(ws, monkeypatch):
    root, rc = ws
    rc("ingest", "trip")
    t = _cache(root) / "transcript.json"
    d = json.loads(t.read_text())
    del d["params"]                                                # as an older RoughCut wrote it
    t.write_text(json.dumps(d))
    calls = []
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: calls.append(1))
    rc("ingest", "trip")
    assert calls == []


@needs_ffmpeg
@pytest.mark.parametrize("name", ["analysis.json", "audio.npz", "transcript.json"])
def test_damaged_cache_file_is_one_line_in_build_and_repaired_by_ingest(ws, name):
    root, rc = ws
    rc("ingest", "trip")
    plan = {"schema": "roughcut.plan/1", "title": "t", "items": [{"clip": "C001", "in": 0.3, "out": 2.0, "why": "x"}]}
    (root / "projects" / "trip" / "plan.json").write_text(json.dumps(plan))
    rc("check", "trip")

    f = _cache(root) / name
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2])                          # what an interrupted old-style write left

    if name != "transcript.json":                                  # a lost transcript just means no words
        out = rc("check", "trip", ok=False)
        assert "C001" in out and "damaged" in out and "roughcut ingest trip" in out
        assert len(out.strip().splitlines()) == 1
    out = rc("ingest", "trip")
    assert "skipped" not in out
    rc("check", "trip")
    proj = _project(root)
    assert [w.text for w in analyze.load_analysis(proj, proj.sources[0]).words] == ["hello"]
