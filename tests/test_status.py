"""`roughcut status` names the first thing to do and never changes anything."""

from __future__ import annotations

import json

import pytest

from roughcut import analyze, cachefile, media, pipeline, status

from .conftest import words_from

ITEM = {"clip": "C001", "in": 1.0, "out": 5.0, "tighten": False, "snap": False}


@pytest.fixture
def ready(fake, monkeypatch):
    """One analysed clip, notes written, nothing planned yet."""
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    proj = fake.project
    monkeypatch.setattr(media, "discover", lambda paths, skip=(): [])
    for s in proj.sources:
        s.missing = s.changed = False
        meta = analyze.SourceCache(proj, s).p("analysis.json")
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"version": analyze.ANALYSIS_VERSION}))
    proj.analysis_dir.mkdir(parents=True, exist_ok=True)
    (proj.analysis_dir / "footage.md").write_text("notes")
    return fake


def said(fake) -> tuple[str, str]:
    out = status.lines(fake.project)
    return "\n".join(out[:-1]), out[-1]


def plan(fake, **more):
    fake.project.plan_file.write_text(json.dumps({"items": [{**ITEM, **more}]}))


def checkable(fake, monkeypatch):
    """Let status check the plan against the analysis in memory."""
    monkeypatch.setattr(
        pipeline, "check", lambda p: (fake.builder(json.loads(p.plan_file.read_text())).build(), {}, {})
    )


def test_what_to_run_next(ready):
    proj, name = ready.project, ready.project.name
    text, todo = said(ready)
    assert "analysed: 1 of 1" in text and "last build: none yet" in text
    assert todo == f"next: write plan.json, or: roughcut draft {name}"
    (proj.analysis_dir / "footage.md").unlink()
    text, todo = said(ready)
    assert "footage.md: none yet" in text and todo == f"next: roughcut pack {name}"
    analyze.SourceCache(proj, proj.sources[0]).p("analysis.json").unlink()
    assert said(ready)[1] == f"next: roughcut ingest {name}"


def test_a_skipped_clip_is_named_and_does_not_send_you_round_in_circles(ready):
    analyze.record_error(ready.project, ready.project.sources[0], "moov atom not found")
    text, todo = said(ready)
    assert "analysed: 0 of 1" in text and "moov atom not found" in text
    assert "ingest" not in todo  # it was tried already


def test_plan_problems_are_listed(ready):
    ready.project.plan_file.write_text('{"items": [{"clip": "C001", "in": 5, "out": 1}]}')
    text, todo = said(ready)
    assert "plan.json: 1 problem(s)" in text and todo.startswith("next: fix plan.json, then: roughcut check")


def test_build_state_and_review_markers(ready, monkeypatch):
    proj = ready.project
    plan(ready, review="is this too long?")
    checkable(ready, monkeypatch)
    text, todo = said(ready)
    assert "to review: 1" in text and "is this too long?" in text and todo.startswith("next: roughcut build")
    out = proj.out_dir / "v1"
    out.mkdir(parents=True)
    (out / "timeline.json").write_text("{}")
    (out / "plan.json").write_bytes(proj.plan_file.read_bytes())
    cachefile.write_text(proj.out_dir / "LATEST", "v1\n")
    text, todo = said(ready)
    assert "last build: v1" in text and "changed since" not in text
    assert "go through the points above" in todo and "import the .fcpxml" in todo
    plan(ready)
    text, todo = said(ready)
    assert "plan.json has changed since" in text and todo.startswith("next: roughcut build")


def test_review_times_of_an_unbuilt_plan_say_so(ready, monkeypatch):
    """They were listed under the last build's name, but no file had them yet (second skill dry run)."""
    checkable(ready, monkeypatch)
    plan(ready, review="is this too long?")
    out = ready.project.out_dir / "v1"
    out.mkdir(parents=True)
    (out / "timeline.json").write_text("{}")
    (out / "plan.json").write_bytes(ready.project.plan_file.read_bytes())
    monkeypatch.setattr(pipeline, "latest_out", lambda proj: out)
    assert "to review: 1\n" in said(ready)[0]
    plan(ready, review="is this too long?", out=6.0)
    text = said(ready)[0]
    assert "plan.json has changed since" in text and "to review: 1 (times as they will be after the next build)" in text


def test_what_status_counts_can_be_looked_up(ready, monkeypatch):
    """Markers that are not review notes are counted too, as `check` does, and a warning says where to read it."""
    checkable(ready, monkeypatch)
    ready.project.plan_file.write_text(
        json.dumps({"items": [{**ITEM, "in": 1.2}], "markers": [{"note": "J-cut here?", "at": {"item": 1}}]})
    )
    text = said(ready)[0]
    assert "to review: nothing" in text and "other markers: 1" in text
    assert "0 warning(s)" in text or "listed by: roughcut check" in text


def test_status_writes_nothing(ready, monkeypatch):
    plan(ready)
    monkeypatch.setattr(pipeline, "check", lambda p: (ready.builder({"items": [ITEM]}).build(), {}, {}))
    root = ready.project.workspace.root
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    status.lines(ready.project)
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == before
