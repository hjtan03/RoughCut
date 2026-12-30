"""Matching a voiceover recording to the numbered lines: the last complete take of each line is
used, and everything doubtful is listed. These tests give the matcher the words a transcript would
hold; the recordings themselves are made up."""

from __future__ import annotations

from pathlib import Path

import pytest

from roughcut import recording
from roughcut.recording import Heard, Recording, find, line_tokens, match
from roughcut.transcribe import normalize
from roughcut.voiceover import parse_script

SCRIPT = parse_script(
    """
## arrival
1. I landed with no plan and one address.
2. The address was wrong, and it had been wrong for three years.
3. So I did what anyone would do and followed a man carrying a fish.

## market
4. The best tofu ever cost four hundred yen.
5. Nobody else was eating it.
6. Then it rained.
"""
)
LINE = {ln.number: ln.text for ln in SCRIPT}


def rec(*parts, name="take.m4a", when="2026-01-01T10:00:00") -> Recording:
    """A recording that says `parts` in turn: a string is read at three words a second, a number
    is a pause of that many seconds (the default pause between parts is 0.4 s)."""
    words, t = [], 0.5
    for part in parts:
        if isinstance(part, (int, float)):
            t += part - 0.4
            continue
        for w in part.split():
            words.append(Heard(round(t, 3), round(t + 0.28, 3), w, normalize(w)))
            t += 0.333
        t += 0.4
    return Recording(Path("/x") / name, name, name, t + 1.0, when, [w for w in words if w.key])


def heard(recs: list[Recording], take) -> str:
    return " ".join(w.text for w in recs[take.rec].words[take.first : take.last + 1])


# ---------------------------------------------------------------- one line in a stream


def test_a_line_is_found_where_it_is_read():
    stream = "okay here we go I landed with no plan and one address right next".split()
    assert find(line_tokens(LINE[1]), [normalize(w) for w in stream]) == [(4, 11, 0.0)]


def test_every_reading_of_a_line_is_found_best_first_and_none_overlap():
    stream = [normalize(w) for w in "then it rained yes then it really rained then it rained".split()]
    assert find(line_tokens(LINE[6]), stream) == [(0, 2, 0.0), (8, 10, 0.0), (4, 7, 0.5)]


def test_half_a_line_is_not_the_line():
    assert find(line_tokens(LINE[5]), "nobody else was".split()) == []
    assert find(line_tokens(LINE[6]), "then it".split()) == []


def test_blanks_are_not_words_to_look_for():
    assert line_tokens("It cost [BLANK: how much?], which is ____ a lot.") == ["it", "cost", "which", "is", "a", "lot"]


# ---------------------------------------------------------------- whole recordings


def test_one_long_take_in_order():
    recs = [rec(*(LINE[n] for n in range(1, 7)))]
    got = match(SCRIPT, recs)
    assert sorted(got.chosen) == [1, 2, 3, 4, 5, 6] and got.missing == [] and got.unused == []
    assert all(t.state == "ok" for t in got.chosen.values())
    assert [heard(recs, got.chosen[n]) for n in (1, 6)] == [LINE[1], LINE[6]]
    assert [t.first for t in got.chosen.values()] == sorted(t.first for t in got.chosen.values())


def test_lines_out_of_order_are_each_found():
    recs = [rec(LINE[4], LINE[6], LINE[1], LINE[5], LINE[3], LINE[2])]
    got = match(SCRIPT, recs)
    assert got.missing == [] and got.unused == []
    assert got.chosen[4].first < got.chosen[6].first < got.chosen[1].first < got.chosen[2].first
    assert all(heard(recs, got.chosen[n]) == LINE[n] for n in LINE)


def test_the_last_complete_take_is_used_and_the_earlier_ones_are_named():
    recs = [rec(LINE[1], LINE[2], LINE[2], LINE[3], LINE[2], LINE[4])]
    got = match(SCRIPT, recs)
    twos = got.takes[2]
    assert len(twos) == 3 and got.chosen[2] is twos[-1]
    assert got.chosen[3].first < got.chosen[2].first  # the retake after line 3 is the one
    assert [u.why for u in got.unused] == ["an earlier take of line 2", "an earlier take of line 2"]


def test_a_false_start_is_not_a_take_and_is_named():
    recs = [rec("I landed with no", LINE[1], "The address was", 1.5, LINE[2])]
    got = match(SCRIPT, recs)
    assert heard(recs, got.chosen[1]) == LINE[1] and heard(recs, got.chosen[2]) == LINE[2]
    assert [u.why for u in got.unused] == ["a false start of line 1", "a false start of line 2"]
    assert got.adlibs == {}


def test_a_half_read_retake_after_a_complete_take_does_not_replace_it():
    recs = [rec(LINE[3], "So I did what anyone would do and followed", 2.0, LINE[4])]
    got = match(SCRIPT, recs)
    assert heard(recs, got.chosen[3]) == LINE[3] and got.chosen[3].state == "ok"
    assert [u.why for u in got.unused] == ["a false start of line 3"]


def test_takes_spread_over_files_use_the_file_recorded_last():
    first = rec(LINE[1], LINE[2], name="b-morning.m4a", when="2026-01-01T09:00:00")
    retake = rec(LINE[2], name="a-evening.m4a", when="2026-01-01T19:00:00")
    recs = sorted([retake, first], key=lambda r: (r.when, r.name))  # the order `listen` gives
    got = match(SCRIPT, recs)
    assert recs[got.chosen[2].rec].name == "a-evening.m4a" and recs[got.chosen[1].rec].name == "b-morning.m4a"
    assert got.missing == [3, 4, 5, 6]


def test_small_changes_of_wording_are_accepted_and_marked_as_changed():
    said = "The address was wrong and it'd been wrong for like three years."
    recs = [rec(LINE[1], said, LINE[3])]
    got = match(SCRIPT, recs)
    take = got.chosen[2]
    assert heard(recs, take) == said and take.state == "changed" and take.complete
    assert got.chosen[1].state == "ok" and got.unused == []


def test_a_name_the_transcript_spells_its_own_way_is_still_the_line():
    script = parse_script("1. We got off at Nakameguro and walked.\n")
    got = match(script, [rec("We got off at Naka Meguro and walked.")])
    assert got.chosen[1].complete


def test_an_ad_lib_after_a_line_stays_with_it_and_is_listed():
    recs = [rec(LINE[5] + " Not one person.", 1.2, LINE[6])]
    got = match(SCRIPT, recs)
    assert got.adlibs == {5: "Not one person."}
    assert heard(recs, got.chosen[5]) == LINE[5] + " Not one person."
    assert heard(recs, got.chosen[6]) == LINE[6] and got.unused == []


def test_an_ad_lib_just_before_a_line_stays_with_it():
    recs = [rec(LINE[4], 1.5, "And honestly nobody else was eating it.")]
    got = match(SCRIPT, recs)
    assert got.adlibs == {5: "And honestly"} and heard(recs, got.chosen[5]).startswith("And honestly nobody")


def test_speech_that_belongs_to_no_line_is_listed_and_not_used():
    recs = [rec(LINE[1], 3.0, "Hang on let me get some water.", 3.0, LINE[2])]
    got = match(SCRIPT, recs)
    (extra,) = got.unused
    assert extra.why == "not in the script" and heard(recs, extra) == "Hang on let me get some water."
    assert got.adlibs == {} and heard(recs, got.chosen[1]) == LINE[1]


def test_ums_between_lines_are_nobodys_business():
    recs = [rec(LINE[1], 2.0, "um", 2.0, LINE[2], 2.0, "okay so", 2.0, LINE[3])]
    got = match(SCRIPT, recs)
    assert got.unused == [] and got.adlibs == {}


def test_lines_never_read_are_missing_not_guessed():
    recs = [rec(LINE[1], LINE[3], LINE[6])]
    got = match(SCRIPT, recs)
    assert got.missing == [2, 4, 5] and sorted(got.chosen) == [1, 3, 6]


def test_a_reading_that_is_barely_the_line_is_used_only_as_uncertain():
    said = "The address had been wrong three years."  # 7 of 12 words, in order
    recs = [rec(LINE[1], 2.0, said, 2.0, LINE[3])]
    got = match(SCRIPT, recs)
    assert got.chosen[2].state == "uncertain" and not got.chosen[2].complete
    assert heard(recs, got.chosen[2]) == said


def test_two_lines_that_sound_alike_each_get_their_own_reading():
    script = parse_script("1. Then it rained in the morning.\n2. Then it rained in the evening.\n")
    recs = [rec("Then it rained in the evening.", 2.0, "Then it rained in the morning.")]
    got = match(script, recs)
    assert heard(recs, got.chosen[1]).endswith("morning.") and heard(recs, got.chosen[2]).endswith("evening.")
    assert got.chosen[1].state == got.chosen[2].state == "ok"


def test_an_empty_recording_leaves_everything_missing():
    got = match(SCRIPT, [rec()])
    assert got.chosen == {} and got.missing == [1, 2, 3, 4, 5, 6]


def test_a_take_never_runs_over_the_end_of_a_file():
    recs = [rec(LINE[1].rsplit(" ", 3)[0], name="a.m4a"), rec("and one address.", name="b.m4a")]
    got = match(SCRIPT, recs)
    assert all(t.rec == 0 for t in got.chosen.values()) and 1 not in {n for n, t in got.chosen.items() if t.complete}


# ---------------------------------------------------------------- takes.json and the summary


class Proj:
    """Enough of a project for takes.json: a name and a folder."""

    def __init__(self, root: Path):
        self.root, self.name = root, "tokyo"


def test_takes_json_says_where_each_take_is_and_keeps_a_breath_around_it(tmp_path):
    recs = [rec(LINE[1], LINE[2], 3.0, LINE[2] + " Honestly.", 3.0, LINE[6])]
    got = match(SCRIPT, recs)
    data = recording.to_json(SCRIPT, recs, got, Proj(tmp_path))
    one, two, six = (data["lines"][n] for n in "126")
    first, last = recs[0].words[0], recs[0].words[7]
    assert one["state"] == "ok" and one["file"] == "take.m4a" and one["takes"] == 1
    assert one["in"] == pytest.approx(first.start - 0.10, abs=1e-3) and first.start - one["in"] <= 0.10
    assert last.end < one["out"] <= last.end + 0.18 and one["out"] < recs[0].words[8].start  # not into line 2
    assert one["words"][0][0] == pytest.approx(0.10, abs=1e-3) and one["words"][-1][2] == "address."
    assert two["takes"] == 2 and two["adlib"] == "Honestly." and two["heard"].endswith("three years. Honestly.")
    assert six["state"] == "ok"
    assert data["lines"]["3"] == {"state": "missing", "text": data["lines"]["3"]["text"]}
    assert [u["why"] for u in data["unused"]] == ["an earlier take of line 2"]
    assert data["files"] == [
        {
            "file": "take.m4a",
            "key": "take.m4a",
            "seconds": recs[0].duration.__round__(2),
            "words": len(recs[0].words),
            "lufs": None,
            "peak": None,
        }
    ]


def test_the_summary_lists_missing_uncertain_changed_adlibs_retakes_and_unused(tmp_path):
    recs = [
        rec(
            LINE[1],
            "The address was wrong and it'd been wrong for like three years.",
            2.0,
            "So I followed a man carrying a fish.",
            2.0,
            LINE[5],
            LINE[5] + " Not one person.",
            3.0,
            "Hang on let me get some water.",
        )
    ]
    data = recording.to_json(SCRIPT, recs, match(SCRIPT, recs), Proj(tmp_path))
    text = recording.summary(SCRIPT, data)
    joined = "\n".join(text)
    assert text[0] == "1 recording, 6 lines: 2 as written, 1 worded differently, 1 uncertain, 2 missing"
    assert (
        "Missing (not found in any recording):\n  4. The best tofu ever cost four hundred yen.\n  6. Then it rained."
        in joined
    )
    assert "Uncertain (used, but check that it is the right line):\n  3. So I did what anyone would do" in joined
    assert "heard: “So I followed a man carrying a fish.”  (take.m4a 0:" in joined
    assert "Worded differently (used as you said it):\n  2. The address was wrong, and it had been" in joined
    assert "Ad-libs kept with their line:\n  5. “Not one person.”" in joined
    assert "Retakes (the last complete one is used): line 5 ×2" in joined
    assert (
        "Said but not used (a whole sentence of your own: say if it should go in):\n  take.m4a 0:" in joined
        and "“Hang on let me get some water.” (not in the script)" in joined
    )


# ---------------------------------------------------------------- what a real try-out got wrong


def test_a_number_is_the_same_written_out_or_in_digits():
    """ "Three thousand was what I had left" was read, heard as "3,000 was…", and reported missing."""
    script = parse_script(
        "1. Three thousand was what I had left after the flight.\n"
        "2. I had nine percent battery and forty minutes to walk.\n"
        "3. It cost $20, which is four hundred and fifty yen more than 1,130.\n"
    )
    recs = [
        rec(
            "3,000 was what I had left after the flight.",
            "I had 9% battery and 40 minutes to walk.",
            "It cost twenty dollars, which is 450 yen more than one thousand one hundred thirty.",
        )
    ]
    found = match(script, recs)
    assert not found.missing and not found.unused
    assert {n: (t.state, t.similarity, t.changes) for n, t in found.chosen.items()} == {
        1: ("ok", 1.0, []),
        2: ("ok", 1.0, []),
        3: ("ok", 1.0, []),
    }
    assert heard(recs, found.chosen[1]).startswith("3,000 was") and heard(recs, found.chosen[2]).endswith("walk.")


def test_a_number_the_recogniser_wrote_as_two_words_is_one_number():
    """`10` and `,000` came out as "ten zero", and "ten thousand" was listed as reworded."""
    script = parse_script("1. Under ten thousand yen a day.\n2. Day one total, 1,130.\n")
    recs = [rec("Under 10 ,000 yen a day.", "Day one total, 1 ,130 .")]
    found = match(script, recs)
    assert [(t.state, t.changes) for t in found.chosen.values()] == [("ok", []), ("ok", [])]
    assert heard(recs, found.chosen[2]).endswith("1 ,130")  # the take runs to the end of the number
    spoken = recording.word_tokens(recs[0].words)
    assert spoken[1:3] == [["ten"], ["thousand"]]
    assert spoken[9:11] == [["one", "thousand", "one", "hundred"], ["thirty"]]


@pytest.mark.parametrize(
    "text,said",
    [
        ("3,000", ["three", "thousand"]),
        ("¥450", ["four", "hundred", "fifty", "yen"]),
        ("9%", ["nine", "percent"]),
        ("1.5 km", ["one", "point", "five", "km"]),
        ("four hundred and fifty", ["four", "hundred", "fifty"]),
        ("salt and five peppers", ["salt", "and", "five", "peppers"]),  # not the "and" of a number
        ("Forty-five", ["forty", "five"]),
        ("10,000,000", ["ten", "million"]),
    ],
)
def test_numbers_as_they_are_said(text, said):
    from roughcut.transcribe import spoken_tokens

    assert spoken_tokens(text) == said


def test_the_recognisers_spelling_is_not_a_change_of_wording():
    """Five lines were listed as "worded differently" for "Wenno", "hand cards" and digits, and the
    one line the reader really reworded was filed "as written" at 93 %."""
    script = parse_script(
        "1. It was dark and quiet. Just shutters and handcarts.\n"
        "2. I was going to Ueno and ended up at the end of the line.\n"
        "3. I told her it was good. She gave me a second piece for free.\n"
    )
    recs = [
        rec(
            "It was dark and quiet. Just shutters and hand cards.",
            "I was going to Wenno and ended up at the end of the line.",
            "I told her it was really good, and she gave me a second piece for free.",
        )
    ]
    found = match(script, recs)
    assert [found.chosen[n].state for n in (1, 2, 3)] == ["ok", "changed", "changed"]
    # A place name spelt another way is one word swapped: listed, with the word, for a person to judge.
    assert found.chosen[2].changes == ["“ueno” → “wenno”"]
    assert found.chosen[3].changes == ["added “really”", "added “and”"]
    assert found.adlibs == {} and not found.unused  # "hand cards." is the end of line 1, not an aside
    assert heard(recs, found.chosen[1]).endswith("hand cards.")


def test_what_differs_is_said_in_words():
    from roughcut.recording import differences

    line = line_tokens("I had nine percent battery and no idea how to ask.")
    assert differences(line, line_tokens("I had nine battery and no clue how to ask them.")) == [
        "left out “percent”",
        "“idea” → “clue”",
        "added “them”",
    ]
    assert differences(line, line) == []
    assert differences(line_tokens("two hand carts"), line_tokens("two handcarts")) == []


def test_the_summary_says_what_differs_which_starts_were_false_and_how_fast_it_was_read(tmp_path):
    script = parse_script("1. I told her it was good. She gave me a second piece for free.\n2. Then it rained on us.\n")
    recs = [
        rec(
            "Then it rained. Sorry.",
            "I told her it was really good, and she gave me a second piece for free.",
            2.0,
            "Honestly, I nearly went back to bed.",
            2.0,
            "Then it rained on us.",
        )
    ]
    found = match(script, recs)
    proj = type("P", (), {"root": tmp_path, "name": "t"})()
    (tmp_path / "voiceover").mkdir()
    takes = recording.to_json(script, recs, found, proj)
    assert takes["lines"]["1"]["changes"] == ["added “really”", "added “and”"]
    out = recording.summary(script, takes, wpm=145)
    text = "\n".join(out)
    assert "     differs: added “really”; added “and”" in out
    assert "False starts left out: line 2" in out
    assert "Said but not used (a whole sentence of your own: say if it should go in):" in out
    pace = recording.summary(script, takes, wpm=100)[-1]
    assert " of voice, read at about 155 words a minute" in pace
    assert "(the first pass kept time for 100: `voiceover_wpm = 155` in roughcut.toml" in pace
    assert "voiceover_wpm" not in out[-1] and "Ad-libs kept" not in text  # 155 is close enough to 145
    # Read at the speed the first pass assumed, there is nothing to change.
    seconds, rate = recording.reading_pace(script, takes)
    assert "voiceover_wpm" not in "\n".join(recording.summary(script, takes, wpm=round(rate)))
