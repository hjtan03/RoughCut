"""Every transcript line that is dropped can be found again: in footage.md, and in report.md when the
edit touched it. The voice detector can miss real speech, and a silent drop would hide that."""
from __future__ import annotations

import json
import re

from roughcut import transcribe as tr
from roughcut.pack import timeline_lines
from roughcut.report import write_report

from .conftest import words_from

LINE = tr.Dropped(3.0, 3.8, "over there, look", tr.NO_VOICE)


def _clean(words, segments, voice, **kw):
    return tr.clean(tr.Transcript(words=words, segments=segments, **kw), vad_speech=voice)


def test_every_dropped_line_keeps_its_time_text_and_reason():
    words = [tr.Word("so", 1.0, 1.3, 0.9), tr.Word("um", 1.4, 1.6, 0.9),
             tr.Word("over", 10.0, 10.3, 0.99), tr.Word("there", 10.3, 10.6, 0.99),
             tr.Word("ghost", 20.0, 20.4, 0.1),
             *[tr.Word("bye", 30.0 + k, 30.5 + k, 0.9) for k in range(4)]]
    segs = [[0, 1], [2, 3], [4], [5], [6], [7], [8]]
    c = _clean(words, segs, [(0.9, 1.7), (29.9, 34.0)])
    assert [w.text for w in c.words] == ["so", "um", "bye", "bye"]
    assert [(d.start, d.end, d.text, d.reason) for d in c.dropped] == [
        (10.0, 10.6, "over there", tr.NO_VOICE), (20.0, 20.4, "ghost", tr.NO_VOICE),
        (32.0, 32.5, "bye", tr.REPEATED), (33.0, 33.5, "bye", tr.REPEATED)]
    # Nothing goes missing without a trace: kept + dropped is everything the recogniser wrote.
    assert len(c.words) + sum(len(d.text.split()) for d in c.dropped) == len(words)


def test_an_unsure_word_dropped_from_a_real_line_is_listed_too():
    words = [tr.Word("okay", 1.0, 1.4, 0.9), tr.Word("hmm", 5.0, 5.3, 0.1)]
    c = _clean(words, [[0, 1]], [(0.9, 1.5)])
    assert [(d.text, d.reason) for d in c.dropped] == [("hmm", tr.UNSURE)]


def test_dropped_lines_survive_the_transcript_file():
    c = _clean([tr.Word("you.", 5.0, 5.5, 0.99)], [[0]], [])
    back = tr.Transcript.from_dict(json.loads(json.dumps(c.to_dict())))
    assert back.dropped == c.dropped and back.dropped[0].text == "you."
    # A transcript from before this was recorded says so, instead of claiming nothing was dropped.
    old = {k: v for k, v in c.to_dict().items() if k != "dropped"}
    assert tr.Transcript.from_dict(old).dropped is None
    assert "dropped" not in tr.Transcript.from_dict(old).to_dict()


def test_footage_md_lists_dropped_lines_in_place(fake):
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so"), (6.0, 6.4, "today")]))
    fake.analyses["C001"].transcript.dropped = [LINE]
    lines = timeline_lines(fake.analyses["C001"])
    at = [i for i, ln in enumerate(lines) if "over there, look" in ln]
    assert len(at) == 1 and "3.00–3.80" in lines[at[0]] and tr.NO_VOICE in lines[at[0]]
    assert "so" in lines[at[0] - 1] or "so" in lines[at[0] - 2]            # in time order, after "so"


def _report(fake, tmp_path, items):
    tl = fake.builder({"items": items}).build()
    path = tmp_path / "report.md"
    write_report(fake.project, tl, path, {}, {}, {}, {}, [], [])
    return tl, path.read_text()


def test_report_lists_a_dropped_line_the_edit_kept_or_cut(fake, tmp_path):
    fake.add("C001", 12.0, words_from([(1.0, 1.4, "so"), (1.5, 2.0, "today"), (6.0, 6.4, "we"), (6.5, 7.0, "go")]))
    fake.analyses["C001"].transcript.dropped = [LINE, tr.Dropped(10.5, 11.0, "far away", tr.NO_VOICE)]
    # Tightened: the pause the line sits in is cut, so the line is gone from the edit.
    tl, text = _report(fake, tmp_path, [{"clip": "C001", "in": 0.8, "out": 7.2}])
    assert [(d.text, d.fate) for d in tl.left_out_lines] == [("over there, look", "cut")]
    row = next(ln for ln in text.splitlines() if "over there, look" in ln)
    assert "3.00–3.80s" in row and "| cut |" in row and re.search(r"\d\d:\d\d:\d\d[:;]\d\d", row), row
    assert "far away" not in text                                          # outside the edit: footage.md only
    # Left as it is: the line is in the edit, without a caption.
    tl, text = _report(fake, tmp_path, [{"clip": "C001", "in": 0.8, "out": 7.2, "tighten": False}])
    assert [(d.text, d.fate) for d in tl.left_out_lines] == [("over there, look", "kept")]


def test_no_section_when_nothing_was_dropped(fake, tmp_path):
    fake.add("C001", 12.0, words_from([(1.0, 1.4, "so"), (1.5, 2.0, "today")]))
    assert "left out of the transcript" not in _report(fake, tmp_path, [{"clip": "C001", "in": 0.8, "out": 3.0}])[1]
