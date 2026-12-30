"""storyboard.json: the first pass, checked and printed. It never decides a cut."""

from __future__ import annotations

import json

import pytest

from roughcut import pipeline, status, storyboard
from roughcut.storyboard import StoryboardError

from .conftest import words_from

GOOD = {
    "schema": "roughcut.storyboard/1",
    "story": "Three days in a city with no plan, told through what we ate.",
    "question": "Can you eat well without booking anything?",
    "target_length": 360,
    "assumptions": ["Target length 6 minutes: nobody said."],
    "moments": [{"clip": "C002", "in": 4.0, "out": 9.0, "note": "the first bite"}],
    "beats": [
        {
            "id": "hook",
            "for": "why this trip, and the question",
            "clips": [{"clip": "C001", "in": 1.0, "out": 4.0}, "C002"],
            "carrier": "voiceover",
            "without_voiceover": "text",
        },
        {"id": "arrival", "for": "first words on camera", "clips": ["C001"], "carrier": "talk"},
        {
            "id": "history",
            "for": "why the market exists",
            "clips": ["C002"],
            "carrier": "voiceover",
            "without_voiceover": "drop",
        },
        {"id": "night", "for": "the city after dark", "clips": [], "carrier": "music"},
    ],
}


@pytest.fixture
def proj(fake):
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    fake.add("C002", 20.0, [])
    fake.project.root.mkdir(parents=True)
    return fake.project


def write(proj, data):
    storyboard.path(proj).write_text(json.dumps(data))


def problems(proj, **changes) -> str:
    with pytest.raises(StoryboardError) as e:
        storyboard.from_dict({**GOOD, **changes}, proj)
    return "\n".join(e.value.errors)


def test_a_project_without_one_has_none(proj):
    assert storyboard.load(proj) is None


def test_a_good_storyboard_loads(proj):
    write(proj, GOOD)
    sb = storyboard.load(proj)
    assert sb.question.startswith("Can you eat well") and sb.target == 360
    assert [b.id for b in sb.beats] == ["hook", "arrival", "history", "night"]
    assert sb.beats[0].clips[1].tin is None  # "C002" alone is the whole clip
    assert sb.beats[1].without_voiceover == "talk"  # nothing changes for a beat with no voiceover in it


def test_without_voiceover_the_dropped_beats_are_gone(proj):
    sb = storyboard.from_dict(GOOD, proj)
    assert [b.id for b in sb.beats_in("no-voiceover")] == ["hook", "arrival", "night"]
    assert [b.carried_by("no-voiceover") for b in sb.beats] == ["text", "talk", "drop", "music"]
    assert len(sb.beats_in("voiceover")) == len(sb.beats_in(None)) == 4


def test_a_voiceover_beat_must_say_what_it_becomes_without_one(proj):
    beats = [{"id": "hook", "for": "x", "carrier": "voiceover"}]
    assert "beats[1].without_voiceover" in problems(proj, beats=beats)


@pytest.mark.parametrize(
    "changes, said",
    [
        ({"question": ""}, "storyboard.question: required"),
        ({"story": None}, "storyboard.story: required"),
        ({"beats": []}, "beats: must be a non-empty list"),
        ({"beats": [{"id": "a", "for": "x", "carrier": "dance"}]}, "beats[1].carrier"),
        ({"beats": [{"id": "a", "carrier": "talk"}]}, "beats[1].for: required"),
        ({"beats": [{"id": "../x", "for": "x", "carrier": "talk"}]}, "beats[1].id"),
        (
            {"beats": [{"id": "a", "for": "x", "carrier": "talk"}, {"id": "A", "for": "y", "carrier": "talk"}]},
            "used twice",
        ),
        ({"beats": [{"id": "a", "for": "x", "carrier": "talk", "clips": ["C009"]}]}, "'C009' is not a clip"),
        (
            {"beats": [{"id": "a", "for": "x", "carrier": "talk", "clips": [{"clip": "C001", "in": 2, "out": 99}]}]},
            "past the end of C001",
        ),
        (
            {"beats": [{"id": "a", "for": "x", "carrier": "talk", "clips": [{"clip": "C001", "in": 5}]}]},
            "both in and out",
        ),
        ({"beats": [{"id": "a", "for": "x", "carrier": "talk", "colour": 1}]}, "unknown key 'colour'"),
        ({"mood": "calm"}, "unknown key 'mood'"),
        ({"target_length": "6 min"}, "target_length"),
        ({"assumptions": "none"}, "assumptions: a list"),
    ],
)
def test_every_problem_is_named(proj, changes, said):
    assert said in problems(proj, **changes)


def test_broken_json_is_one_plain_error(proj):
    storyboard.path(proj).write_text("{not json")
    with pytest.raises(StoryboardError, match="not valid JSON"):
        storyboard.load(proj)


def test_it_prints_as_one_line_per_beat(proj):
    out = storyboard.lines(storyboard.from_dict(GOOD, proj), proj)
    text = "\n".join(out)
    assert out[0].startswith("story: Three days") and out[1].startswith("question: Can you")
    assert "length asked for: 6:00" in text
    assert "beats: 4 (2 voiceover, 1 talking on camera, 1 music, no talking); without voiceover: 3" in text
    hook = next(ln for ln in out if " hook " in ln)
    assert "voiceover (without it: text on screen)" in hook and "C001 1–4, C002 (whole clips: 0:23" in hook
    assert "no clips named" in next(ln for ln in out if " night " in ln)
    assert "assumptions:" in text and "  - Target length 6 minutes: nobody said." in text


def test_in_a_mode_it_prints_what_carries_each_beat_there(proj):
    out = storyboard.lines(storyboard.from_dict(GOOD, proj), proj, "no-voiceover")
    assert "text on screen" in next(ln for ln in out if " hook " in ln)
    gone = next(ln for ln in out if " history " in ln)
    assert gone.strip().startswith("–") and "left out" in gone


def test_a_beat_no_plan_item_belongs_to_is_a_warning(proj):
    sb = storyboard.from_dict(GOOD, proj)
    notes = storyboard.plan_notes(sb, ["hook", "Arrival", "", "teaser"], "voiceover")
    assert len(notes) == 1 and "history, night" in notes[0]
    # Without voiceover the history beat is dropped on purpose: not missing.
    assert "history" not in storyboard.plan_notes(sb, ["hook", "arrival"], "no-voiceover")[0]
    assert storyboard.plan_notes(sb, ["hook", "arrival", "history", "night"], "voiceover") == []


def test_a_plan_that_names_no_beat_is_left_alone(proj):
    """A plan from `roughcut draft` files its items under scene names, not beats."""
    sb = storyboard.from_dict(GOOD, proj)
    assert storyboard.plan_notes(sb, ["Shibuya", "", "teaser"], "voiceover") == []


def test_check_warns_about_the_plan_and_names_a_broken_storyboard(proj, fake, monkeypatch):
    from roughcut.plan import Plan

    plan = Plan.from_dict({"items": [{"clip": "C001", "in": 1.0, "out": 5.0, "section": "hook"}]})
    write(proj, GOOD)
    assert "arrival, history, night" in pipeline._storyboard_notes(proj, plan)[0]
    storyboard.path(proj).write_text("[]")
    assert "roughcut storyboard t" in pipeline._storyboard_notes(proj, plan)[0]


def test_status_lists_storyboard_problems_and_says_what_to_do(proj, monkeypatch):
    from roughcut import media

    monkeypatch.setattr(media, "discover", lambda paths, skip=(): [])
    write(proj, {**GOOD, "question": ""})
    out = "\n".join(status.lines(proj))
    assert "storyboard.json: 1 problem(s)" in out and "storyboard.question: required" in out


# ---------------------------------------------------------------- one storyboard, two edits


def test_a_beat_can_be_in_one_edit_only(proj):
    """A beat cut for length from the voiceover edit had to be deleted, and was gone for both."""
    beats = [*GOOD["beats"], {"id": "breakfast", "for": "the big bread", "carrier": "talk", "only": "no-voiceover"}]
    sb = storyboard.from_dict({**GOOD, "beats": beats}, proj)
    assert [b.id for b in sb.beats_in("voiceover")] == ["hook", "arrival", "history", "night"]
    assert [b.id for b in sb.beats_in("no-voiceover")] == ["hook", "arrival", "night", "breakfast"]
    assert [b.id for b in sb.beats_in(None)] == ["hook", "arrival", "history", "night", "breakfast"]
    assert "(only in the no-voiceover edit)" in next(ln for ln in storyboard.lines(sb, proj) if " breakfast " in ln)
    assert "left out" in next(ln for ln in storyboard.lines(sb, proj, "voiceover") if " breakfast " in ln)
    assert "breakfast" not in "\n".join(storyboard.brief(sb, "voiceover"))
    assert storyboard.plan_notes(sb, ["hook", "arrival", "history", "night"], "voiceover") == []
    assert "only: the one edit this beat is in" in problems(proj, beats=[{**beats[-1], "only": "sometimes"}])


def test_assumptions_can_belong_to_one_edit(proj):
    """Each report printed the other edit's decisions under "Decided without asking"."""
    given = {"both": ["Captions off."], "voiceover": ["Line 10 shown as text."], "no-voiceover": ["Bridge clip out."]}
    sb = storyboard.from_dict({**GOOD, "assumptions": given}, proj)
    assert sb.assumed("voiceover") == ["Captions off.", "Line 10 shown as text."]
    assert sb.assumed("no-voiceover") == ["Captions off.", "Bridge clip out."]
    assert sb.assumed(None) == [
        "Captions off.",
        "(voiceover edit) Line 10 shown as text.",
        "(no-voiceover edit) Bridge clip out.",
    ]
    assert "  - Bridge clip out." not in storyboard.lines(sb, proj, "voiceover")
    assert storyboard.from_dict(GOOD, proj).assumed("voiceover") == ["Target length 6 minutes: nobody said."]
    assert "storyboard.assumptions: unknown key 'lazy'" in problems(proj, assumptions={"lazy": ["x"]})
    assert "storyboard.assumptions.voiceover: a list of sentences" in problems(proj, assumptions={"voiceover": "x"})
