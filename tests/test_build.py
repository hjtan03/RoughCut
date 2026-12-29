from fractions import Fraction

import pytest

from roughcut.build import Black, BuildError, Piece, chunk_captions
from roughcut.plan import PlanError

from .conftest import words_from

TALK = [
    (1.0, 1.4, "so"),
    (1.45, 1.9, "today"),
    (1.95, 2.3, "we're"),
    (2.35, 2.8, "in"),
    (2.85, 3.4, "taipei"),
    # 1.5 s pause
    (4.9, 5.2, "um"),
    # 0.4 s
    (5.6, 6.0, "the"),
    (6.05, 6.5, "market"),
    (6.55, 7.0, "is"),
    (7.05, 7.6, "huge"),
]


def plan(*items, **extra):
    return {"schema": "roughcut.plan/1", "items": list(items), **extra}


def test_tighten_removes_long_pause_and_filler(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5})).build()
    pieces = tl.pieces
    assert len(pieces) == 2, [(p.src_in, p.src_out) for p in pieces]
    # first piece ends after "taipei" with a breath, second starts before "the"
    assert 3.4 < pieces[0].src_out < 3.75
    assert 5.3 < pieces[1].src_in < 5.6
    reasons = " ".join(r.reason for r in tl.removed)
    assert "filler" in reasons
    # "um" never appears in what is kept
    assert all(w.text != "um" for p in pieces for w in p.words)


def test_lead_and_tail_dead_air_trimmed(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.0, "out": 11.0})).build()
    assert tl.pieces[0].src_in == pytest.approx(0.9, abs=0.15)
    assert tl.pieces[-1].src_out == pytest.approx(7.8, abs=0.25)


def test_tighten_false_keeps_range_exactly(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5, "tighten": False, "snap": False})).build()
    assert len(tl.pieces) == 1
    assert tl.pieces[0].src_in == pytest.approx(0.5, abs=1 / 29.97)
    assert tl.duration == pytest.approx(8.0, abs=0.04)


def test_laugh_between_lines_is_kept(fake):
    words = words_from([(1.0, 2.0, "that's"), (2.0, 2.5, "crazy"), (4.5, 5.0, "anyway"), (5.0, 5.5, "yes")])
    fake.add("C001", 8.0, words, loud=[(2.6, 4.3)])
    tl = fake.builder(plan({"clip": "C001", "in": 0.8, "out": 6.0})).build()
    assert len(tl.pieces) == 1  # the 2 s "pause" is a laugh: not removed


def test_in_point_inside_word_moves_to_nearer_side(fake):
    fake.add("C001", 12.0, words_from(TALK))
    # 2.4 is early in "in" (2.35-2.8): start before the word
    tl = fake.builder(plan({"clip": "C001", "in": 2.4, "out": 3.6, "tighten": False})).build()
    assert tl.pieces[0].src_in <= 2.35 + 1e-6
    assert any("before the word" in w for w in tl.warnings)
    # 2.75 is late in "in": start after it, before "taipei"
    tl = fake.builder(plan({"clip": "C001", "in": 2.75, "out": 3.6, "tighten": False})).build()
    assert 2.8 - 1e-6 <= tl.pieces[0].src_in <= 2.85 + 1e-6


def test_out_point_early_in_word_stops_before_it(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.8, "out": 2.9, "tighten": False})).build()
    assert tl.pieces[0].src_out <= 2.85 + 1 / 29.97


def test_broll_edges_are_not_snapped(fake):
    fake.add("C001", 20.0, [])
    tl = fake.builder(plan({"clip": "C001", "in": 3.217, "out": 6.583})).build()
    p = tl.pieces[0]
    assert p.src_in == pytest.approx(3.217, abs=0.5 / 29.97)


def test_range_split_at_camera_cut(fake):
    fake.add("C001", 20.0, [], cuts=[5.0, 9.0])
    tl = fake.builder(plan({"clip": "C001", "in": 2.0, "out": 12.0})).build()
    spans = [(round(p.src_in, 2), round(p.src_out, 2)) for p in tl.pieces]
    assert len(spans) == 3
    assert spans[0][1] <= 5.0 + 1e-6 and spans[1][0] >= 5.0 - 1e-6
    assert any("camera cut" in w for w in tl.warnings)


def test_sliver_of_next_shot_trimmed(fake):
    fake.add("C001", 20.0, [], cuts=[5.0])
    tl = fake.builder(plan({"clip": "C001", "in": 1.0, "out": 5.1, "snap": False})).build()
    assert len(tl.pieces) == 1
    out_f = round(tl.pieces[0].src_out * 30000 / 1001)
    assert out_f <= round(5.0 * 30000 / 1001)


def test_no_frame_of_next_shot_after_rounding(fake):
    # cut lands between frame boundaries; the piece must stop on the cut frame exactly
    fake.add("C001", 20.0, [], cuts=[5.0101])
    tl = fake.builder(plan({"clip": "C001", "in": 1.0, "out": 5.02, "snap": False})).build()
    p = tl.pieces[0]
    cut_f = round(5.0101 * 30000 / 1001)
    assert p.src_in_f + round(p.tl_dur) <= cut_f


def test_jump_cuts_alternate_punch(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5})).build()
    scales = [p.scale for p in tl.pieces]
    assert scales == [1.0, pytest.approx(1.12)]


def test_punch_number_and_none(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5, "punch": 1.3})).build()
    assert all(p.scale == pytest.approx(1.3) for p in tl.pieces)
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5, "punch": "none"})).build()
    assert all(p.scale == 1.0 for p in tl.pieces)


def test_no_drift_over_many_pieces(fake):
    fake.add("C001", 600.0, [])
    items = [{"clip": "C001", "in": i * 3.0 + 0.013, "out": i * 3.0 + 1.517, "snap": False} for i in range(150)]
    tl = fake.builder(plan(*items)).build()
    pos = 0
    for el in tl.elements:
        assert el.tl_start == pos
        pos += el.tl_dur
    assert tl.total_frames == pos
    # every edge lands within half a frame of where it was asked for (lengths can differ by one frame)
    half = 0.5 / float(tl.rate) + 1e-9
    for i, p in enumerate(tl.pieces):
        assert abs(p.src_in - (i * 3.0 + 0.013)) <= half
        assert abs(p.src_in + p.tl_dur / float(tl.rate) - (i * 3.0 + 1.517)) <= 1.5 / float(tl.rate)
        assert abs(p.tl_dur / float(tl.rate) - 1.504) <= 1 / float(tl.rate) + 1e-9


def test_mixed_rates_quantise_to_timeline(fake):
    fake.add("C001", 30.0, [], rate="30000/1001")
    fake.add("C002", 30.0, [], rate="25")
    tl = fake.builder(
        plan(
            {"clip": "C001", "in": 1, "out": 3, "snap": False},
            {"clip": "C002", "in": 1, "out": 3, "snap": False},
            timeline={"fps": "29.97"},
        )
    ).build()
    assert tl.rate == Fraction(30000, 1001)
    assert tl.pieces[1].src_in_f == 25  # source frames at 25 fps
    assert tl.pieces[1].tl_dur == 60  # 2 s at 29.97


def test_black_and_anchors(fake):
    fake.add("C001", 12.0, words_from(TALK))
    fake.add("C002", 10.0, [])
    tl = fake.builder(
        plan(
            {"clip": "C002", "in": 1, "out": 3},
            {"black": 0.7},
            {"clip": "C001", "in": 0.5, "out": 8.5},
            labels=[
                {"text": "market", "at": {"clip": "C001", "t": 6.1}, "dur": 2},
                {"text": "day 1", "at": {"item": 3}, "dur": 1.5, "style": "day"},
            ],
        )
    ).build()
    assert isinstance(tl.elements[1], Black)
    market, day = tl.overlays
    # "market" appears exactly when the word is said
    p2 = tl.pieces[-1]
    expected = p2.tl_start + round((6.1 - p2.src_in) * float(tl.rate))
    assert abs(market.tl_start - expected) <= 1
    assert day.tl_start == tl.pieces[1].tl_start


def test_anchor_in_removed_pause_snaps_forward(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(
        plan({"clip": "C001", "in": 0.5, "out": 8.5}, labels=[{"text": "x", "at": {"clip": "C001", "t": 4.2}}])
    ).build()
    assert tl.overlays[0].tl_start == tl.pieces[1].tl_start


def test_anchor_outside_edit_is_an_error(fake):
    fake.add("C001", 12.0, words_from(TALK))
    with pytest.raises(BuildError) as e:
        fake.builder(
            plan({"clip": "C001", "in": 0.5, "out": 3.5}, labels=[{"text": "x", "at": {"clip": "C001", "t": 10.0}}])
        ).build()
    assert "not in the edit" in str(e.value)


def test_repeat_warning_but_teaser_allowed(fake):
    fake.add("C001", 20.0, [])
    tl = fake.builder(
        plan({"clip": "C001", "in": 2, "out": 4, "section": "teaser"}, {"clip": "C001", "in": 1, "out": 6})
    ).build()
    assert not any("already used" in w for w in tl.warnings)
    tl = fake.builder(plan({"clip": "C001", "in": 2, "out": 4}, {"clip": "C001", "in": 1, "out": 6})).build()
    assert any("already used" in w for w in tl.warnings)


def test_unknown_clip_and_bad_plan(fake):
    fake.add("C001", 20.0, [])
    with pytest.raises(BuildError):
        fake.builder(plan({"clip": "C009", "in": 0, "out": 1})).build()
    with pytest.raises(PlanError) as e:
        fake.builder(plan({"clip": "C001", "in": 3, "out": 1, "punchh": 2}))
    msg = str(e.value)
    assert "out (1.0) must be after in" in msg and "unknown key 'punchh'" in msg


def test_out_past_end_is_clamped_with_warning(fake):
    fake.add("C001", 5.0, [])
    tl = fake.builder(plan({"clip": "C001", "in": 4, "out": 9})).build()
    assert tl.pieces[0].src_out <= 5.0 + 1e-6
    assert any("past the end" in w for w in tl.warnings)


def test_spoken_captions_skip_fillers_and_follow_edit(fake):
    fake.add("C001", 12.0, words_from(TALK))
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 8.5}, captions="spoken")).build()
    text = " ".join(c.text for c in tl.captions)
    assert "um" not in text.split()
    assert text.startswith("so today")
    for a, b in zip(tl.captions, tl.captions[1:]):
        assert a.end <= b.start + 1e-9


def test_caption_lines_are_balanced():
    words = [(i * 0.3, i * 0.3 + 0.25, f"w{i}") for i in range(7)]
    cues = chunk_captions(words, max_words=6, max_seconds=10)
    assert [len(c.text.split()) for c in cues] == [4, 3]


def test_a_caption_line_never_runs_across_two_plan_items(fake):
    """Two teaser moments from different clips, cut tightly together, came out as one caption line:
    "at that, Honestly one of" (the end of one thought and the start of another)."""
    fake.add("C001", 10.0, words_from([(1.0, 1.3, "look"), (1.35, 1.6, "at"), (1.65, 2.0, "that,")]))
    fake.add(
        "C002", 10.0, words_from([(3.0, 3.4, "Honestly"), (3.45, 3.7, "one"), (3.75, 4.0, "of"), (4.05, 4.5, "them")])
    )
    tl = fake.builder(
        plan(
            {"clip": "C001", "in": 0.9, "out": 2.05, "snap": False},
            {"clip": "C002", "in": 2.95, "out": 4.6, "snap": False},
            captions="spoken",
        )
    ).build()
    assert [c.text for c in tl.captions] == ["look at that,", "Honestly one of them"]
    cut = tl.pieces[1].tl_start / float(tl.rate)
    assert tl.captions[0].end <= cut + 1e-6 <= tl.captions[1].start + 0.06


def test_a_caption_line_still_runs_across_a_removed_pause_inside_one_item(fake):
    fake.add(
        "C001", 10.0, words_from([(1.0, 1.3, "we"), (1.35, 1.7, "walked"), (3.0, 3.3, "to"), (3.35, 3.9, "Shibuya")])
    )
    tl = fake.builder(plan({"clip": "C001", "in": 0.9, "out": 4.0}, captions="spoken")).build()
    assert len(tl.pieces) == 2 and [c.text for c in tl.captions] == ["we walked to Shibuya"]


def test_label_overlap_same_position_warns(fake):
    fake.add("C001", 20.0, [])
    tl = fake.builder(
        plan(
            {"clip": "C001", "in": 1, "out": 8},
            labels=[
                {"text": "a", "at": {"tl": 1.0}, "style": "place"},
                {"text": "b", "at": {"tl": 2.0}, "style": "place"},
            ],
        )
    ).build()
    assert any("same position" in w for w in tl.warnings)


def test_wordless_reaction_piece_is_trimmed_to_the_reaction(fake):
    words = words_from([(1.0, 2.0, "that's"), (2.0, 2.6, "crazy")])
    fake.add("C001", 12.0, words, cuts=[3.0], loud=[(4.0, 5.0)])
    tl = fake.builder(plan({"clip": "C001", "in": 0.8, "out": 6.5})).build()
    last = tl.pieces[-1]
    assert last.src_in == pytest.approx(3.75, abs=0.05) and last.src_out == pytest.approx(5.35, abs=0.05)


def test_two_camera_cuts_a_frame_apart_do_not_let_the_flash_frame_through(fake):
    """Cuts at frames 14 and 15 (23.976): the piece before must end on 14, not step on to 15."""
    fake.add("C001", 1.0, [], cuts=[0.594, 0.625], rate="24000/1001")
    tl = fake.builder({"items": [{"clip": "C001", "in": 0.0, "out": 1.0}]}).build()
    first = tl.pieces[0]
    assert first.src_in_f == 0 and first.tl_dur == 14  # frames 0..13
    for p in tl.pieces:
        assert not (p.src_in_f < 14 <= p.src_in_f + p.tl_dur - 1)
        assert not (p.src_in_f < 15 <= p.src_in_f + p.tl_dur - 1)
