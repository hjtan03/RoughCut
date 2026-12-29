"""An in or out point a few hundredths of a second inside a word's edge never cuts into the word."""
from __future__ import annotations

import pytest

from .conftest import words_from

WORDS = [(1.0, 1.98, "alpha"), (2.0, 2.8, "bravo"), (2.82, 3.4, "charlie"), (3.42, 4.0, "delta")]


def _clip(fake):
    fake.add("C001", 8.0, words_from(WORDS), speech_spans=[(1.0, 4.0)])      # continuous talking
    voice = fake.audio["C001"].voice_db
    voice[220:226] = -45.0           # the "v" of "bravo": a dip in the voice band, 0.2 s into the word
    voice[318:324] = -45.0           # and one inside "charlie"
    return fake


@pytest.mark.parametrize("tin", [2.0, 2.01, 2.02, 2.03, 2.05])
def test_in_point_just_after_a_word_start_never_cuts_into_the_word(fake, tin):
    tl = _clip(fake).builder({"items": [{"clip": "C001", "in": tin, "out": 5.0, "tighten": False}]}).build()
    p = tl.pieces[0]
    # For 2.01–2.03 the piece started at 2.20 s, in the middle of "bravo", which was lost: no warning.
    assert p.src_in <= 2.0 + 1 / 29.97, f"in {tin} moved to {p.src_in:.3f}s, inside “bravo” (2.00–2.80)"
    assert [w.text for w in p.words][0] == "bravo"


@pytest.mark.parametrize("tout", [3.4, 3.39, 3.38, 3.36])
def test_out_point_just_before_a_word_end_never_cuts_into_the_word(fake, tout):
    tl = _clip(fake).builder({"items": [{"clip": "C001", "in": 0.5, "out": tout, "tighten": False}]}).build()
    p = tl.pieces[0]
    # For 3.38 and 3.39 the piece ended at about 3.2 s, inside "charlie".
    assert p.src_out >= 3.4 - 1 / 29.97, f"out {tout} moved to {p.src_out:.3f}s, inside “charlie” (2.82–3.40)"
    assert [w.text for w in p.words][-1] == "charlie"
