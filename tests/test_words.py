"""`roughcut words`: times that put a cut inside a sentence without guessing."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from roughcut import words as wm
from roughcut.cli import main

from .conftest import words_from

SAID = [
    (1.0, 1.3, "So"),
    (1.3, 1.6, "today"),
    (2.0, 2.3, "um,"),
    (2.6, 3.0, "this"),
    (3.0, 3.15, "is"),
    (3.15, 3.5, "the"),
    (3.9, 4.3, "Best"),
    (4.3, 4.8, "tofu!"),
    (5.5, 5.52, "guy"),
]


@pytest.fixture
def talk(fake, monkeypatch):
    fake.add("C001", 20.0, words_from(SAID), cuts=[10.0])
    fake.add("C002", 20.0, words_from([(1.0, 1.4, "Best"), (1.5, 1.9, "tofu"), (2.5, 2.9, "ever")]))
    monkeypatch.setattr(wm, "load_analysis", lambda proj, src: fake.analyses[src.id])

    class Ready(wm.Builder):
        def __init__(self, proj, plan, settings=None):
            super().__init__(proj, plan, settings=settings)
            self._analysis, self._audio = fake.analyses, fake.audio

    monkeypatch.setattr(wm, "Builder", Ready)
    return fake


def table(fake, span=None):
    return wm.table(fake.project, fake.project.sources[0], span)


def test_every_word_has_the_values_for_the_plan(talk):
    lines = table(talk)
    row = next(ln for ln in lines if "this" in ln)
    assert row.split()[:4] == ["2.60", "3.00", "0.30", "this"]
    assert next(ln for ln in lines if ln.endswith("  is")).split()[2] == "·"  # no silence before it
    assert "filler: tightening cuts it" in next(ln for ln in lines if "um," in ln)
    assert "times are a guess" in next(ln for ln in lines if "guy" in ln)


def test_a_range_keeps_the_words_it_touches_and_the_cuts_in_it(talk):
    rows = table(talk, (3.1, 4.0))[2:]
    assert [r.split()[-1] for r in rows] == ["is", "the", "Best"]
    assert any("camera cut at 10.00" in ln for ln in table(talk, (5.0, 12.0)))
    assert "nobody talks between 12.0 and 14.0 s" in table(talk, (12.0, 14.0))[0]


@pytest.mark.parametrize("text, span", [("8-17", (8, 17)), ("8.5–17", (8.5, 17)), ("1:02 - 1:10.5", (62, 70.5))])
def test_ranges(text, span):
    assert wm.parse_range(text) == span


@pytest.mark.parametrize("text", ["8", "a-b", "9-3", "1-2-3", ""])
def test_a_bad_range_says_how_to_write_one(text):
    with pytest.raises(ValueError, match="is not a range|ends before it starts"):
        wm.parse_range(text)


def test_find_ignores_capitals_punctuation_and_fillers(talk):
    words = words_from(SAID)
    assert wm.find(words, "best tofu", {"um"}) == [(6, 7)]
    assert wm.find(words, "Today, this is", {"um"}) == [(1, 4)]
    assert wm.find(words, "um this", {"um"}) == [(2, 3)]
    assert wm.find(words, "today is", {"um"}) == []
    assert wm.find(words, "?!", {"um"}) == []


def test_find_reads_a_number_however_the_recogniser_split_it():
    """footage.md printed "1,130 yen"; the words were `1` and `,130`, and the phrase was "not said"."""
    split = words_from([(0.0, 0.3, "total."), (0.4, 0.5, "1"), (0.5, 0.9, ",130"), (1.0, 1.3, "yen.")])
    whole = words_from([(0.0, 0.3, "total."), (0.4, 0.9, "1,130"), (1.0, 1.3, "yen.")])
    assert wm.find(split, "1,130 yen", set()) == [(1, 3)]
    assert wm.find(split, "Total. 1,130", set()) == [(0, 2)]
    assert wm.find(whole, "1,130 yen", set()) == [(1, 2)]
    assert wm.find(whole, "130 yen", set()) == []  # never from the middle of a word


def test_a_found_phrase_is_a_plan_item_that_builds_to_those_words(talk):
    out = wm.find_lines(talk.project, talk.project.sources, "best tofu")
    items = [json.loads(ln) for ln in out if ln.lstrip().startswith("{")]
    assert [(i["clip"], i["in"], i["out"]) for i in items] == [("C001", 3.9, 4.8), ("C002", 1.0, 1.9)]
    tl = talk.builder({"items": items[:1]}).build()
    assert [w.text for p in tl.pieces for w in p.words] == ["Best", "tofu!"]
    a, b = tl.pieces[0].src_in, tl.pieces[-1].src_out
    assert f"  builds as {a:.2f}–{b:.2f}, {tl.duration:.1f} s" in out


def test_words_that_run_together_are_pointed_out(talk):
    text = "\n".join(wm.find_lines(talk.project, talk.project.sources[:1], "is the"))
    assert "“this” runs straight into it" in text and "runs straight into “" not in text.split("\n")[-1]
    assert "too short for a shot" in "\n".join(wm.find_lines(talk.project, talk.project.sources[:1], "is"))
    assert "unsure of the times" in "\n".join(wm.find_lines(talk.project, talk.project.sources[:1], "tofu"))


def test_not_said(talk):
    with pytest.raises(ValueError, match="not in the transcript of any clip.*fewer words"):
        wm.find_lines(talk.project, talk.project.sources, "nope")


def test_the_command_needs_a_clip_or_a_phrase():
    r = CliRunner().invoke(main, ["words", "x"])
    assert r.exit_code == 2 and "--find" in r.output
    r = CliRunner().invoke(main, ["words", "x", "C001", "1-2", "--find", "a"])
    assert r.exit_code == 2 and "not both" in r.output
