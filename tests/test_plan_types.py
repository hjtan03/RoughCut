"""Whatever is in plan.json, parsing ends in a Plan or a PlanError that names the problem.
Never a TypeError/AttributeError, and never a silently wrong value."""

from __future__ import annotations

import copy
import json
import math

import pytest

from roughcut.plan import Plan, PlanError

FULL = {
    "schema": "roughcut.plan/1",
    "title": "Trip",
    "notes": "n",
    "timeline": {"fps": "29.97", "width": 1920, "height": 1080},
    "items": [
        {
            "clip": "C001",
            "in": 1.0,
            "out": 4.0,
            "why": "a",
            "tighten": True,
            "punch": 1.1,
            "volume_db": -3,
            "review": "check",
            "allow_repeat": False,
            "section": "Intro",
            "snap": True,
        },
        {"black": 1.0, "why": "beat", "section": "Intro"},
        {"clip": "C002", "in": 0.0, "out": 2.0, "why": "b", "punch": "none", "volume_db": "mute"},
    ],
    "labels": [
        {
            "text": "Tokyo",
            "at": {"clip": "C001", "t": 1.5, "item": 1, "offset": 0.2},
            "dur": 2.0,
            "style": "place",
            "chapter": True,
        },
        {"text": "x", "at": {"item": 3, "offset": 0.5}, "style": {"font": "Inter"}},
    ],
    "markers": [{"at": {"tl": 2.0}, "note": "look"}],
    "music": [{"file": "song.mp3", "from": {"item": 1}, "to": {"item": 3}, "gain_db": -20, "file_in": 3.0}],
    "captions": [{"text": "hi", "at": {"clip": "C001", "t": 1.2}, "dur": 1.5}],
    "rejected": [],
    "storyboard": [],
    "style": {},
}

JUNK = [
    None,
    True,
    False,
    0,
    -1,
    3,
    1.5,
    "",
    "x",
    "30",
    "false",
    [],
    {},
    [1],
    ["a"],
    {"a": 1},
    float("nan"),
    float("inf"),
    -float("inf"),
    1e308,
]


def _paths(node, here=()):
    """Every position in the plan: each value, and each container itself."""
    yield here
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _paths(v, here + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _paths(v, here + (i,))


def _set(plan, path, value):
    node = plan
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = value


def _delete(plan, path):
    node = plan
    for step in path[:-1]:
        node = node[step]
    del node[path[-1]]


def _check_types(plan: Plan):
    """A plan that parsed holds exactly the types the build relies on."""

    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    def anchor(a):
        assert number(a.offset)
        assert a.tl is None or number(a.tl)
        assert a.clip is None or (isinstance(a.clip, str) and number(a.t))
        assert a.item is None or (type(a.item) is int and a.item >= 1)
        assert a.tl is not None or a.clip is not None or a.item is not None

    assert isinstance(plan.title, str) and plan.title and isinstance(plan.notes, str)
    assert plan.fps is None or isinstance(plan.fps, str)
    assert plan.width is None or type(plan.width) is int
    assert plan.height is None or type(plan.height) is int
    for it in plan.items:
        assert isinstance(it.why, str) and isinstance(it.section, str)
        assert "None" not in (it.why, it.section)
        if hasattr(it, "clip"):
            assert isinstance(it.clip, str) and number(it.tin) and number(it.tout) and it.tout > it.tin
            assert it.tighten is None or type(it.tighten) is bool
            assert type(it.allow_repeat) is bool and type(it.snap) is bool
            assert it.punch in ("auto", "none") or (number(it.punch) and 1.0 <= it.punch <= 2.0)
            assert it.volume_db is None or number(it.volume_db)
            assert isinstance(it.review, str) and it.review != "None"
        else:
            assert number(it.dur) and 0 < it.dur <= 30
    for lb in plan.labels:
        anchor(lb.at)
        assert isinstance(lb.text, str) and lb.text.strip() and number(lb.dur) and lb.dur > 0
        assert isinstance(lb.style, (str, dict)) and type(lb.chapter) is bool
    for mk in plan.markers:
        anchor(mk.at)
        assert isinstance(mk.note, str)
    for mu in plan.music:
        anchor(mu.start)
        if mu.end is not None:
            anchor(mu.end)
        assert isinstance(mu.file, str) and mu.file and number(mu.gain_db) and number(mu.file_in)
    for at, text, dur in plan.caption_lines:
        anchor(at)
        assert isinstance(text, str) and number(dur) and dur > 0
    assert plan.captions in ("spoken", "none", "custom")


def test_full_plan_parses():
    plan = Plan.from_dict(copy.deepcopy(FULL))
    _check_types(plan)
    assert len(plan.items) == 3 and len(plan.labels) == 2 and plan.music[0].gain_db == -20.0


def test_any_value_replaced_by_junk_is_a_plan_or_a_plan_error():
    tried = errors = 0
    for path in _paths(FULL):
        if not path:
            continue
        for junk in JUNK:
            plan = copy.deepcopy(FULL)
            _set(plan, path, junk)
            tried += 1
            try:
                _check_types(Plan.from_dict(plan))
            except PlanError as e:
                errors += 1
                assert e.errors and all(isinstance(m, str) and m for m in e.errors), (path, junk)
            except Exception as e:  # noqa: BLE001 - this is the point of the test
                pytest.fail(f"{type(e).__name__} for {'.'.join(map(str, path))} = {junk!r}: {e}")
    assert tried > 1000 and errors > tried / 2


def test_any_key_removed_is_a_plan_or_a_plan_error():
    for path in _paths(FULL):
        if not path:
            continue
        plan = copy.deepcopy(FULL)
        _delete(plan, path)
        try:
            _check_types(Plan.from_dict(plan))
        except PlanError:
            pass


@pytest.mark.parametrize("junk", JUNK + ["plan", [FULL]])
def test_top_level_junk(junk):
    with pytest.raises(PlanError):
        Plan.from_dict(junk)


def _with(path, value):
    plan = copy.deepcopy(FULL)
    _set(plan, path, value)
    return plan


@pytest.mark.parametrize(
    "path, value, says",
    [
        # The four cases from the review.
        (("labels", 0, "at", "offset"), "0.5", "labels[1].at.offset: must be a number of seconds"),
        (("music", 0, "gain_db"), "loud", "music[1].gain_db: must be a number of dB"),
        (("music", 0, "file_in"), [], "music[1].file_in: must be a number of seconds"),
        (("timeline",), "30", "timeline: an object like"),
        (("captions", 0, "dur"), "2", "captions[1].dur: must be a number of seconds"),
        # Values that used to pass and mean something else.
        (("items", 0, "snap"), "false", "items[1].snap: true or false"),
        (("items", 0, "allow_repeat"), "no", "items[1].allow_repeat: true or false"),
        (("items", 0, "punch"), True, "items[1].punch"),
        (("items", 0, "in"), float("nan"), "items[1].in: must be a number of seconds"),
        (("labels", 0, "at", "item"), True, "labels[1].at.item: an item number"),
        (("labels", 0, "at", "typo"), 1, "labels[1].at: unknown key 'typo'"),
        (("labels",), 5, "labels: must be a list"),
        (("timeline", "width"), "1920", "timeline.width: a whole number of pixels"),
    ],
)
def test_wrong_values_are_named(path, value, says):
    with pytest.raises(PlanError) as e:
        Plan.from_dict(_with(path, value))
    assert any(says in m for m in e.value.errors), e.value.errors


def test_null_on_an_optional_key_means_not_set():
    plan = copy.deepcopy(FULL)
    plan["items"][0].update(
        {
            "review": None,
            "why": None,
            "section": None,
            "punch": None,
            "tighten": None,
            "snap": None,
            "allow_repeat": None,
            "volume_db": None,
        }
    )
    plan["labels"][0].update({"dur": None, "style": None, "chapter": None})
    plan["labels"][0]["at"]["offset"] = None
    plan["music"][0].update({"gain_db": None, "file_in": None, "from": None, "to": None})
    plan["captions"][0]["dur"] = None
    plan.update({"timeline": None, "title": None, "notes": None, "markers": None})
    got = Plan.from_dict(plan)
    _check_types(got)
    first = got.items[0]
    assert (first.review, first.why, first.punch, first.snap, first.allow_repeat) == ("", "", "auto", True, False)
    assert got.labels[0].dur == 2.5 and got.labels[0].at.offset == 0.0 and got.labels[0].style == "place"
    assert got.music[0].gain_db == -18.0 and got.music[0].start.item == 1 and got.music[0].end is None
    assert got.title == "RoughCut" and got.fps is None and got.markers == []


def test_plan_file_with_nulls_is_reported_by_the_cli_without_a_traceback(tmp_path):
    import os
    from click.testing import CliRunner
    from roughcut.cli import main

    (tmp_path / "roughcut.toml").write_text("")
    proj = tmp_path / "projects" / "trip"
    proj.mkdir(parents=True)
    from dataclasses import asdict
    from .conftest import media_info

    clip = {
        "id": "C001",
        "path": "/x/a.mov",
        "info": asdict(media_info()),
    }  # a project needs a clip to get as far as the plan
    (proj / "project.json").write_text(json.dumps({"name": "trip", "footage": [], "sources": [clip]}))
    (proj / "plan.json").write_text(json.dumps(_with(("timeline",), "30")))
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        res = CliRunner().invoke(main, ["check", "trip"])
    finally:
        os.chdir(cwd)
    assert res.exit_code != 0 and "Traceback" not in res.output and res.exception.__class__.__name__ == "SystemExit"
    assert "plan.json has problems" in res.output and "timeline: an object like" in res.output
