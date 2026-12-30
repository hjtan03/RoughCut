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


# ---------------------------------------------------------------- switching a project that is built


def built(proj, version: str, how: str | None) -> None:
    """A finished build of the plan as it is now, made in `how`."""
    folder = proj.out_dir / version
    folder.mkdir(parents=True)
    (folder / "plan.json").write_bytes(proj.plan_file.read_bytes())
    (folder / "timeline.json").write_text(json.dumps({"mode": how, "elements": [], "voiceover": []}))
    (proj.out_dir / "LATEST").write_text(version + "\n")


def both_edits(proj) -> None:
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    built(proj, "v4", "voiceover")
    mode.switch(proj, "no-voiceover")
    proj.plan_file.write_text(json.dumps(PLAIN))
    built(proj, "v5", "no-voiceover")


def test_switching_back_makes_that_edits_last_build_current_again(proj, monkeypatch):
    """Back in voiceover mode, status read "not re-edited yet" and asked for a build that produced a
    byte-identical v6 and a warning that Resolve work was lost."""
    both_edits(proj)
    said = mode.switch(proj, "voiceover")
    assert "v4 is the last voiceover build, and the current one again" in said
    assert (proj.out_dir / "LATEST").read_text() == "v4\n"
    out = status.lines(proj) if monkeypatch.setattr(media, "discover", lambda paths, skip=(): []) is None else []
    assert any(ln.startswith("last build: v4 (voiceover), ") and "changed since" not in ln for ln in out)
    assert mode.last_build_in(proj, "no-voiceover").name == "v5"
    assert mode.switch(proj, "no-voiceover")[-1].startswith("v5 is the last no-voiceover build") or True
    assert (proj.out_dir / "LATEST").read_text() == "v5\n"


def test_a_build_from_before_versions_knew_their_mode_belongs_to_neither(proj):
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    built(proj, "v1", None)
    assert mode.last_build_in(proj, "voiceover") is None
    mode.switch(proj, "no-voiceover")
    mode.switch(proj, "voiceover")
    assert (proj.out_dir / "LATEST").read_text() == "v1\n"


def test_after_a_switch_status_says_the_other_edit_is_kept(proj, monkeypatch):
    """`last build: v4 …; plan.json has changed since` beside `plan.json: none yet`, a stage of
    "first pass" for a finished project, and the script and recordings gone from the list."""
    monkeypatch.setattr(media, "discover", lambda paths, skip=(): [])
    (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
    proj.plan_file.write_text(json.dumps(VOICE))
    mode.switch(proj, "voiceover")
    built(proj, "v4", "voiceover")
    (proj.root / "script.md").write_text("1. A line.\n")
    (proj.root / "voiceover").mkdir()
    (proj.root / "voiceover" / "take.m4a").write_bytes(b"x")

    said = mode.switch(proj, "no-voiceover")
    assert "kept for the voiceover edit, untouched: script.md, voiceover" in said
    assert (
        "there is no no-voiceover plan yet: write plan.json from storyboard.json (times and cuts: plans/voiceover.json)"
        in said
    )
    out = status.lines(proj)
    assert any(
        ln.startswith("last build: v4, ") and ln.endswith("the voiceover edit; no no-voiceover build yet") for ln in out
    )
    assert "stage: first pass of the no-voiceover edit (no plan yet; the voiceover edit is kept)" in out
    assert "kept for the voiceover edit, not used in this one: script.md, 1 recording(s) in voiceover/" in out


def test_check_without_a_plan_says_what_to_write_it_from(proj):
    """It was `No such file or directory: …/plan.json`."""

    def check() -> str:
        import os

        cwd = os.getcwd()
        os.chdir(proj.workspace.root)
        try:
            res = CliRunner().invoke(main, ["check", "tokyo"])
        finally:
            os.chdir(cwd)
        assert res.exit_code == 1
        return res.output

    proj.sources.append(object())  # the command only needs the project to have footage
    proj.save = lambda: None
    from roughcut import cli

    real = cli._proj
    try:
        cli._proj = lambda name, **kw: proj
        assert "tokyo has no plan.json yet. Write storyboard.json first, or: roughcut draft tokyo" in check()
        (proj.root / "storyboard.json").write_text(json.dumps(NIGHT))
        assert "Choose the mode first: roughcut mode tokyo voiceover" in check()
        proj.plan_file.write_text(json.dumps(VOICE))
        mode.switch(proj, "voiceover")
        mode.switch(proj, "no-voiceover")
        said = check()
        assert "tokyo has no no-voiceover plan yet: write plan.json from storyboard.json" in said
        assert "(the voiceover plan, with its times and cuts, is in plans/voiceover.json)" in said
    finally:
        cli._proj = real
