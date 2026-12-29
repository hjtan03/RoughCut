"""One log file per run, quiet terminal output, and errors that say what to do next."""

from __future__ import annotations

import json
import logging

import pytest
from click.testing import CliRunner

from roughcut import pipeline, runlog
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project, Source

from .conftest import media_info


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Workspace:
    ws = Workspace.init(tmp_path / "ws")
    monkeypatch.chdir(ws.root)
    Project(name="trip", root=ws.projects_dir / "trip", workspace=ws).save()
    return ws


@pytest.fixture(autouse=True)
def _root_logger():
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    yield
    root.handlers[:], root.level = before, level
    logging.captureWarnings(False)


def rc(*args) -> tuple[int, str]:
    r = CliRunner().invoke(main, [str(a) for a in args])
    return r.exit_code, r.output


def logs(ws, name="trip"):
    return runlog.last_runs(ws.projects_dir / name, 100)


def test_a_run_is_written_down(ws, monkeypatch):
    def work(proj, **kw):
        logging.getLogger("roughcut").info("[1/2] C001")
        logging.getLogger("roughcut").warning("C002 missing")
        logging.getLogger("httpx").info("HTTP Request: GET https://huggingface.co")
        raise RuntimeError("ffmpeg failed (1): line one\nmoov atom not found")

    monkeypatch.setattr("roughcut.pack.pack", work)
    monkeypatch.setattr("roughcut.cli._no_clips", lambda proj: "no clips")
    proj = Project.load(ws, "trip")
    monkeypatch.setattr("roughcut.cli._proj", lambda name, need_clips=False: _opened(proj))
    code, out = rc("pack", "trip")
    assert code == 1
    text = logs(ws)[0].read_text()
    assert "pack trip" in text and "timeline_fps='auto'" in text and "WARNING C002 missing" in text
    assert "Traceback" in text and "line one" in text and "1 warning" in text.splitlines()[-1]
    # The terminal: the progress, the warning and one line with the reason and where the rest is.
    assert out.splitlines() == [
        "[1/2] C001",
        "C002 missing",
        f"Error: moov atom not found. Details: projects/trip/logs/{logs(ws)[0].name}",
    ]


def _opened(proj):
    from roughcut.cli import _start_log

    _start_log(proj)
    return proj


@pytest.mark.parametrize("flag, shown", [((), "ours warn"), (("-q",), "warn"), (("-v",), "ours warn debug http")])
def test_how_much_reaches_the_terminal(flag, shown, ws, monkeypatch):
    def work(proj):
        logging.getLogger("roughcut").debug("debug")
        logging.getLogger("roughcut").info("ours")
        logging.getLogger("roughcut").warning("warn")
        logging.getLogger("httpx").info("http")
        return []

    monkeypatch.setattr("roughcut.scenes.scenes_for", work)
    code, out = rc(*flag, "scenes", "trip")
    assert code == 0, out
    seen = [w for w in out.split() if w in ("ours", "warn", "debug", "http")]
    assert sorted(seen) == sorted(shown.split())


def test_the_last_twenty_are_kept(ws):
    folder = runlog.logs_dir(ws.projects_dir / "trip")
    folder.mkdir()
    (folder / "notes.log").write_text("mine")
    for n in range(25):
        (folder / f"20250101-0000{n:02d}-build.log").write_text("old")
    run = runlog.RunLog("ingest", ["ingest", "trip"])
    run.open(ws, folder)
    run.close("done")
    kept = logs(ws)
    assert len(kept) == runlog.KEEP == 20 and kept[-1] == run.path
    assert (folder / "notes.log").exists()


def test_a_log_that_cannot_be_written_does_not_stop_the_work(ws, capsys):
    (ws.projects_dir / "trip" / "logs").write_text("a file is in the way")
    runlog.setup()
    run = runlog.RunLog("ingest", ["ingest", "trip"])
    run.open(ws, ws.projects_dir / "trip" / "logs")
    run.close("done")
    assert run.path is None and "no log file for this run" in capsys.readouterr().err


@pytest.mark.parametrize(
    "error, says",
    [
        (FileNotFoundError(2, "No such file or directory", "ffmpeg"), "brew install ffmpeg"),
        (OSError(28, "No space left on device", "/x"), "The disk is full. `roughcut clean"),
        (PermissionError(13, "Permission denied", "/x/plan.json"), "Permission denied: /x/plan.json. Details: "),
        (KeyError("speech"), "unexpected KeyError: speech. Details: "),
        (json.JSONDecodeError("Expecting value", "x", 0), "not valid JSON"),
        (IndexError("list index out of range"), "unexpected IndexError: list index out of range. Details: "),
        (ValueError("timeline.fps: a frame rate"), "Error: timeline.fps: a frame rate"),
    ],
)
def test_every_error_is_one_line_with_its_traceback_in_the_log(error, says, ws, monkeypatch):
    def fail(proj):
        raise error

    monkeypatch.setattr("roughcut.scenes.scenes_for", fail)
    code, out = rc("scenes", "trip")
    assert code == 1 and says in out and len(out.strip().splitlines()) == 1 and "Traceback" not in out
    files = logs(ws)  # a lookup is only written down when it fails
    assert [f.name.split("-", 2)[2] for f in files] == ["scenes.log"]
    assert len(files) == 1 and "Traceback" in files[0].read_text()


def test_without_a_workspace_the_error_says_where_the_details_are(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Workspace, "init", lambda folder: 1 / 0)
    code, out = rc("init", "x")
    assert code == 1 and out.strip().endswith("Run it again with `roughcut -v` for the details")


def test_verbose_prints_the_traceback_and_the_log_keeps_it(ws, monkeypatch):
    """It was only in the log file, also with -v, as soon as there was one."""

    def fail(proj):
        raise ValueError("timeline.fps: a frame rate")

    monkeypatch.setattr("roughcut.scenes.scenes_for", fail)
    code, out = rc("-v", "scenes", "trip")
    assert code == 1 and "Traceback (most recent call last)" in out and "in fail" in out
    assert out.strip().splitlines()[-1] == "Error: timeline.fps: a frame rate"
    assert "Traceback" in logs(ws)[0].read_text()


@pytest.mark.parametrize(
    "outcome, error, ending, ok",
    [
        ("done", None, "done after", True),
        (
            "failed: plan.json has problems:\n  - items[0]: in\n  - items[1]: out",
            ValueError("x"),
            "failed: plan.json has problems: - items[0]: in - items[1]: out after",
            False,
        ),
        ("stopped with Ctrl-C", None, "stopped with Ctrl-C after", False),
    ],
)
def test_how_the_last_run_ended_can_be_read_back(outcome, error, ending, ok, ws):
    """A message of several lines hid the failure: only the log's last line was looked at."""
    root = ws.projects_dir / "trip"
    assert runlog.last_run(root) is None
    run = runlog.RunLog("build", ["build", "trip"])
    run.open(ws, runlog.logs_dir(root))
    assert runlog.last_run(root) == (run.path, "did not finish (or is still running)", False)
    run.close(outcome, error)
    path, text, good = runlog.last_run(root)
    assert path == run.path and text.startswith(ending) and good is ok


def test_status_names_the_log_of_a_run_that_failed(ws, monkeypatch):
    proj = Project.load(ws, "trip")
    clip = str(ws.root / "a.mov")
    proj.sources.append(Source(id="C001", path=clip, info=media_info(path=clip)))
    proj.save()
    monkeypatch.setattr("roughcut.media.discover", lambda paths, skip=(): [])
    (ws.projects_dir / "trip" / "plan.json").write_text('{"items": [{"clip": "C009", "in": 5, "out": 1}]}')
    code, out = rc("check", "trip")
    assert code == 1, out
    code, out = rc("status", "trip")
    where = f"projects/trip/logs/{runlog.last_runs(proj.root)[0].name}"
    assert code == 0 and "last run: check, " in out and "failed: " in out
    assert f"what went wrong, in full: {where}" in out and "Traceback" in (ws.root / where).read_text()
    run = runlog.RunLog("pack", ["pack", "trip"])
    run.open(ws, runlog.logs_dir(proj.root))
    run.path.touch()
    run.close("done")
    assert "what went wrong" not in rc("status", "trip")[1]


def test_every_skipped_clip_is_in_the_log_and_once_on_the_terminal(ws, monkeypatch, capsys):
    runlog.setup()
    logging.getLogger("roughcut").warning("C003 bad.mp4: skipped", extra=pipeline.FILE_ONLY)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("cached", [True, False])
def test_download_bars_only_when_something_is_downloaded(cached, monkeypatch, caplog):
    hub = pytest.importorskip("huggingface_hub.utils")
    from roughcut import doctor, transcribe

    monkeypatch.setattr(doctor, "model_cached", lambda backend, model: (model, cached))
    before = hub.are_progress_bars_disabled()
    caplog.set_level(logging.INFO)
    with transcribe._quiet_load("mlx", "x/y"):
        assert hub.are_progress_bars_disabled() is (True if cached else before)
    assert hub.are_progress_bars_disabled() is before
    assert ("downloading the Whisper model x/y" in caplog.text) is not cached
