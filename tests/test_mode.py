"""Two ways to edit one project: each keeps its own plan, and switching loses nothing."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from roughcut import media, mode, status
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project

from .test_storyboard import GOOD

VOICE = {"title": "with voice", "items": [{"clip": "C001", "in": 1.0, "out": 5.0}]}
PLAIN = {"title": "without", "items": [{"clip": "C001", "in": 2.0, "out": 4.0}]}
# A storyboard that names no clips, for a project that has none.
NIGHT = {**GOOD, "moments": [], "beats": [{"id": "night", "for": "the city after dark", "carrier": "music"}]}


@pytest.fixture
def proj(tmp_path):
    ws = Workspace.init(tmp_path / "ws")
    p = Project(name="tokyo", root=ws.project_dir("tokyo"), workspace=ws)
    p.save()
    return p


def plan(proj) -> dict | None:
    return json.loads(proj.plan_file.read_text()) if proj.plan_file.is_file() else None


def test_a_project_starts_with_no_mode(proj):
    assert mode.read(proj) is None


def test_the_first_choice_keeps_the_plan_that_is_there(proj):
    proj.plan_file.write_text(json.dumps(VOICE))
    said = mode.switch(proj, "voiceover")
    assert mode.read(proj) == "voiceover" and plan(proj) == VOICE
    assert "plan.json is kept as the voiceover plan" in said


def test_switching_both_ways_brings_each_plan_back_untouched(proj):
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")

    said = mode.switch(proj, "no-voiceover")
    assert plan(proj) is None  # a different edit, not the voiceover edit with holes: it is written fresh
    assert "parked the voiceover plan in plans/voiceover.json" in said
    assert any("no no-voiceover plan yet" in ln for ln in said)
    proj.plan_file.write_text(json.dumps(PLAIN))

    mode.switch(proj, "voiceover")
    assert plan(proj) == VOICE and json.loads(mode.parked(proj, "no-voiceover").read_text()) == PLAIN
    mode.switch(proj, "no-voiceover")
    assert plan(proj) == PLAIN and json.loads(mode.parked(proj, "voiceover").read_text()) == VOICE
    assert not mode.parked(proj, "no-voiceover").exists()


def test_choosing_the_mode_it_is_already_in_changes_nothing(proj):
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    assert mode.switch(proj, "voiceover") == ["tokyo is already in voiceover mode"]
    assert plan(proj) == VOICE


def test_a_switch_stopped_half_way_is_finished_by_running_it_again(proj):
    """The plan was parked and the program stopped before the mode was written down."""
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    mode.parked(proj, "voiceover").parent.mkdir()
    proj.plan_file.rename(mode.parked(proj, "voiceover"))
    mode.switch(proj, "voiceover")
    assert plan(proj) == VOICE and not mode.parked(proj, "voiceover").exists()


def test_other_files_of_the_project_are_never_moved(proj):
    (proj.root / "storyboard.json").write_text(json.dumps(GOOD))
    (proj.root / "script.md").write_text("1. A line.\n")
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    mode.switch(proj, "no-voiceover")
    assert (proj.root / "script.md").read_text() == "1. A line.\n"
    assert json.loads((proj.root / "storyboard.json").read_text()) == GOOD


def test_an_unknown_mode_is_refused(proj):
    with pytest.raises(ValueError, match="voiceover, no-voiceover"):
        mode.switch(proj, "silent")


def test_a_damaged_state_file_reads_as_no_mode(proj):
    mode.state_file(proj).write_text("{")
    assert mode.read(proj) is None
    mode.state_file(proj).write_text(json.dumps({"mode": "karaoke"}))
    assert mode.read(proj) is None


def rc(proj, *args):
    import os

    cwd = os.getcwd()
    os.chdir(proj.workspace.root)
    try:
        return CliRunner().invoke(main, list(args))
    finally:
        os.chdir(cwd)


def test_the_command_shows_and_switches(proj):
    proj.plan_file.write_text(json.dumps(VOICE))
    out = rc(proj, "mode", "tokyo").output
    assert "no mode chosen yet" in out and "voiceover: no plan yet" in out
    assert "tokyo is now in voiceover mode" in rc(proj, "mode", "tokyo", "voiceover").output
    rc(proj, "mode", "tokyo", "no-voiceover")
    out = rc(proj, "mode", "tokyo").output
    assert "tokyo: no-voiceover mode" in out
    assert "  voiceover: plans/voiceover.json" in out and "  no-voiceover: no plan yet" in out
    res = rc(proj, "mode", "tokyo", "silent")
    assert res.exit_code != 0 and "voiceover" in res.output


def test_the_storyboard_command(proj):
    res = rc(proj, "storyboard", "tokyo")
    assert res.exit_code == 1 and "has no storyboard.json yet" in res.output
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    out = rc(proj, "storyboard", "tokyo").output
    assert "question: Can you eat well" in out and "Next: roughcut mode tokyo voiceover" in out
    (proj.root / "storyboard.json").write_text(json.dumps({**NIGHT, "question": ""}))
    res = rc(proj, "storyboard", "tokyo")
    assert res.exit_code == 1 and "storyboard.json has problems" in res.output and "Traceback" not in res.output


# ---------------------------------------------------------------- status


def said(proj, monkeypatch) -> list[str]:
    monkeypatch.setattr(media, "discover", lambda paths, skip=(): [])
    return status.lines(proj)


def test_status_of_a_project_edited_the_old_way_says_nothing_new(proj, monkeypatch):
    """A plan and no storyboard: made by `draft` or by hand. It is not asked for a first pass."""
    proj.plan_file.write_text(json.dumps(PLAIN))
    out = "\n".join(said(proj, monkeypatch))
    assert "mode" not in out and "storyboard" not in out and "stage" not in out


def test_status_of_a_new_project_points_at_the_first_pass(proj, monkeypatch):
    out = said(proj, monkeypatch)
    assert "storyboard.json: none yet" in out and "stage: first pass" in out
    assert "mode: not chosen" not in out  # one thing at a time: the storyboard comes first


def test_status_walks_through_the_first_pass(proj, monkeypatch):
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    out = said(proj, monkeypatch)
    assert "storyboard.json: 1 beat · Can you eat well without booking anything?" in out
    assert "mode: not chosen" in out and "stage: first pass" in out

    mode.switch(proj, "voiceover")
    out = said(proj, monkeypatch)
    assert "mode: voiceover" in out and "stage: first pass" in out

    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "no-voiceover")
    out = said(proj, monkeypatch)
    assert "mode: no-voiceover (the voiceover plan is kept in plans/voiceover.json)" in out


def test_status_asks_for_the_mode_once_the_storyboard_is_there(ready, monkeypatch):
    proj = ready.project
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    assert status.lines(proj)[-1] == "next: roughcut mode t voiceover   (or: no-voiceover)"
    mode.switch(proj, "no-voiceover")
    assert status.lines(proj)[-1] == "next: write plan.json from storyboard.json"


def test_status_asks_for_the_storyboard_when_only_the_mode_is_chosen(ready, monkeypatch):
    mode.switch(ready.project, "voiceover")
    out = status.lines(ready.project)
    assert "storyboard.json: none yet" in out
    assert out[-1].startswith("next: write storyboard.json (the story, the question, the beats)")


def test_the_stage_follows_the_build(proj):
    assert status.stage(proj, False) == "first pass"
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    mode.switch(proj, "no-voiceover")
    assert status.stage(proj, False) == "first pass"
    proj.plan_file.write_text(json.dumps(PLAIN))
    assert status.stage(proj, False) == "first pass (plan written, not built yet)"
    assert status.stage(proj, True) == "built"
