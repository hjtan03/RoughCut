"""Pictures under a voiceover line take the line's length; nothing else in the edit moves."""

from __future__ import annotations

from fractions import Fraction

import pytest

from roughcut.build import Black, BuildError, Piece
from roughcut.config import Settings
from roughcut.metrics import timeline_metrics
from roughcut.voiceover import VoiceLine, fit

from .conftest import FakeProject, words_from

RATE = Fraction(30000, 1001)
S = Settings()
LEAD, GAP, TAIL = 9, 10, 12  # 0.3 s, 0.35 s and 0.4 s at 29.97


def frames(seconds: float) -> int:
    return round(seconds * float(RATE))


def line(number: int, seconds: float, text: str = "the best tofu ever", **more) -> VoiceLine:
    return VoiceLine(number=number, text=text, seconds=seconds, **more)


@pytest.fixture
def trip(tmp_path):
    """B-roll clips of 20 s each (one camera shot), and a clip of talking."""
    fake = FakeProject(tmp_path)
    for n in range(1, 6):
        fake.add(f"C00{n}", 20.0, [])
    fake.add("C009", 30.0, words_from([(1.0, 1.5, "so"), (1.6, 2.2, "here"), (2.3, 3.0, "we"), (3.1, 3.8, "are")]))
    return fake


def build(fake, items, lines, **extra):
    b = fake.builder({"items": items, **extra})
    b.voice = {ln.number: ln for ln in lines}
    return b.build()


def broll(clip, tin, tout, vo, **more):
    return {"clip": clip, "in": tin, "out": tout, "vo": vo, **more}


TALK = {"clip": "C009", "in": 0.8, "out": 4.0}


def block_frames(tl, *items) -> int:
    return sum(e.tl_dur for e in tl.elements if e.item in items)


# ---------------------------------------------------------------- one line


def test_a_picture_grows_to_the_length_of_its_line(trip):
    tl = build(trip, [broll("C001", 5.0, 7.0, 1)], [line(1, 4.0)])
    (pc,) = tl.pieces
    assert pc.tl_dur == LEAD + frames(4.0) + TAIL
    (cue,) = tl.voice
    assert (cue.line, cue.tl_start, cue.tl_dur, cue.short, cue.items) == (1, LEAD, frames(4.0), 0, [1])
    assert pc.src_in == pytest.approx(5.0, abs=0.02) and pc.src_out > 9.0  # it grew forwards first


def test_a_picture_is_trimmed_from_its_end_when_the_line_is_short(trip):
    tl = build(trip, [broll("C001", 5.0, 15.0, 1)], [line(1, 2.0)])
    (pc,) = tl.pieces
    assert pc.tl_dur == LEAD + frames(2.0) + TAIL
    assert pc.src_in == pytest.approx(5.0, abs=0.02)


def test_several_pictures_share_the_change_and_add_up_exactly(trip):
    items = [broll("C001", 5.0, 7.0, 1), broll("C002", 2.0, 5.0, 1), broll("C003", 1.0, 2.0, 1)]
    for seconds in (3.3, 6.0, 9.17, 14.9):
        tl = build(trip, items, [line(1, seconds)])
        assert tl.total_frames == LEAD + frames(seconds) + TAIL or tl.total_frames == LEAD + frames(seconds) + TAIL + 1
        assert sum(p.tl_dur for p in tl.pieces) == tl.total_frames
        assert tl.voice[0].short == 0


def test_growing_goes_backwards_once_the_shot_ends(trip):
    tl = build(trip, [broll("C001", 16.0, 19.0, 1)], [line(1, 8.0)])
    (pc,) = tl.pieces
    assert pc.src_out <= 20.0 + 1e-6 and pc.src_in < 13.0
    assert tl.voice[0].short == 0


def test_two_lines_under_one_picture_keep_a_pause_between_them(trip):
    tl = build(trip, [broll("C001", 2.0, 6.0, [1, 2])], [line(1, 2.0), line(2, 3.0)])
    one, two = tl.voice
    assert two.tl_start == one.tl_start + one.tl_dur + GAP
    assert tl.total_frames == LEAD + frames(2.0) + GAP + frames(3.0) + TAIL


def test_a_lines_own_gap_overrides_the_setting(trip):
    tl = build(trip, [broll("C001", 2.0, 6.0, [1, 2])], [line(1, 2.0, gap=1.0), line(2, 3.0)])
    assert tl.voice[1].tl_start == tl.voice[0].tl_start + tl.voice[0].tl_dur + frames(1.0)


def test_the_picture_changes_just_before_the_next_line(trip):
    tl = build(trip, [broll("C001", 2.0, 6.0, 1), broll("C002", 2.0, 6.0, 2)], [line(1, 2.0), line(2, 3.0)])
    first, second = tl.pieces
    one, two = tl.voice
    assert one.tl_start + one.tl_dur <= first.tl_start + first.tl_dur  # line 1 ends on its own picture
    assert second.tl_start == two.tl_start - LEAD  # the cut leads the voice
    assert (one.items, two.items) == ([1], [2])


# ---------------------------------------------------------------- the rest of the edit


def test_talking_on_camera_and_black_beats_are_never_resized(trip):
    plain = trip.builder({"items": [TALK, {"black": 1.0}]}).build()
    for seconds in (2.0, 9.0):
        tl = build(
            trip, [TALK, broll("C001", 2.0, 6.0, 1), {"black": 1.0}, TALK | {"allow_repeat": True}], [line(1, seconds)]
        )
        talk = [e for e in tl.elements if isinstance(e, Piece) and e.clip == "C009"]
        assert [(p.src_in, p.src_out, p.tl_dur) for p in talk[: len(plain.pieces)]] == [
            (p.src_in, p.src_out, p.tl_dur) for p in plain.pieces
        ]
        black = next(e for e in tl.elements if isinstance(e, Black))
        assert black.tl_dur == plain.elements[-1].tl_dur


def test_a_label_on_a_picture_moves_with_it(trip):
    labels = [{"text": "market", "at": {"item": 3}, "dur": 1.0}]
    short = build(
        trip,
        [TALK, broll("C001", 2.0, 6.0, 1), broll("C002", 2.0, 4.0, 2)],
        [line(1, 2.0), line(2, 2.0)],
        labels=labels,
    )
    long = build(
        trip,
        [TALK, broll("C001", 2.0, 6.0, 1), broll("C002", 2.0, 4.0, 2)],
        [line(1, 7.0), line(2, 2.0)],
        labels=labels,
    )
    for tl in (short, long):
        assert tl.overlays[0].tl_start == next(p for p in tl.pieces if p.item == 3).tl_start
    assert long.overlays[0].tl_start - short.overlays[0].tl_start == frames(7.0) - frames(2.0)


def test_footage_used_elsewhere_is_never_grown_into(trip):
    """C001 5–7 is under the line, 7.5–12 is shown later: the first may not run into the second."""
    items = [broll("C001", 5.0, 7.0, 1), {"clip": "C001", "in": 7.5, "out": 12.0, "tighten": False}]
    tl = build(trip, items, [line(1, 6.0)])
    cover, later = tl.pieces
    assert cover.src_out <= 7.5 + 1e-6 and cover.src_in < 5.0  # forwards up to the other use, then backwards
    assert not any("already used" in w for w in tl.warnings)


def test_room_limits_how_far_a_picture_grows(trip):
    tl = build(trip, [broll("C001", 5.0, 7.0, 1, room=[4.0, 8.0])], [line(1, 9.0)])
    pc = tl.pieces[0]
    assert pc.src_in >= 4.0 - 1e-6 and pc.src_out <= 8.0 + 1e-6
    assert tl.voice[0].short > 0


def test_a_picture_never_grows_across_a_camera_cut(tmp_path):
    fake = FakeProject(tmp_path)
    fake.add("C001", 20.0, [], cuts=[8.0])
    tl = build(fake, [broll("C001", 5.0, 7.0, 1)], [line(1, 4.0)])
    pc = tl.pieces[0]
    assert pc.src_out <= 8.0 + 1e-6 and pc.src_in < 5.0


# ---------------------------------------------------------------- not enough, or too much, picture


def test_when_the_footage_runs_out_a_gap_of_the_missing_length_is_left_and_said(trip):
    tl = build(trip, [broll("C001", 5.0, 7.0, 1, room=[4.0, 8.0])], [line(1, 9.0)])
    pc, gap = tl.elements
    need = LEAD + frames(9.0) + TAIL
    assert isinstance(gap, Black) and gap.short_for == 1 and gap.why == "no picture for voiceover line 1"
    assert pc.tl_dur + gap.tl_dur == need
    cue = tl.voice[0]
    assert cue.short == cue.tl_start + cue.tl_dur - (pc.tl_start + pc.tl_dur)
    warning = next(w for w in tl.warnings if "voiceover line 1 needs" in w)
    assert "is left as a gap" in warning and '"vo": 1' in warning and "shorten the line" in warning
    # A fix is offered: unused wordless footage, the same clip first, the stretch that is long enough first.
    assert "Not used yet nearby: C001 8.0–20.0, C001 0.0–4.0, C002 0.0–20.0" in warning
    assert any(m.note.startswith("VOICEOVER: line 1 has no picture for") for m in tl.markers)


def test_every_line_has_picture_under_all_of_it_when_there_is_enough_footage(trip):
    items = [
        TALK,
        broll("C001", 2.0, 5.0, 1),
        broll("C002", 2.0, 5.0, [2, 3]),
        TALK | {"allow_repeat": True},
        broll("C003", 2.0, 5.0, 4),
        broll("C004", 2.0, 5.0, 4),
    ]
    lines = [line(1, 6.5), line(2, 1.2), line(3, 8.8), line(4, 2.6)]
    tl = build(trip, items, lines)
    for cue in tl.voice:
        assert cue.short == 0
        under = [
            e for e in tl.elements if e.tl_start < cue.tl_start + cue.tl_dur and cue.tl_start < e.tl_start + e.tl_dur
        ]
        assert under and all(isinstance(e, Piece) and e.under_voice and cue.line in e.vo for e in under)


def test_a_line_shorter_than_its_pictures_drops_the_last_ones(trip):
    items = [broll("C001", 2.0, 6.0, 1), broll("C002", 2.0, 6.0, 1), broll("C003", 2.0, 6.0, 1), TALK]
    tl = build(trip, items, [line(1, 1.0)])
    assert [p.item for p in tl.pieces] == [1, 4]
    assert tl.pieces[0].tl_dur == LEAD + frames(1.0) + TAIL
    assert any("line 1 is shorter than its pictures: items 2 and 3 left out" in n for n in tl.voice_notes)


def test_a_picture_is_not_trimmed_below_the_shortest_shot_while_others_can_give(trip):
    items = [broll("C001", 2.0, 3.5, 1), broll("C002", 2.0, 10.0, 1)]
    tl = build(trip, items, [line(1, 3.0)])
    first, second = tl.pieces
    assert first.tl_dur >= frames(S.voiceover_min_shot)
    assert first.tl_dur + second.tl_dur == LEAD + frames(3.0) + TAIL


# ---------------------------------------------------------------- how a line is used


def test_a_skipped_line_takes_its_pictures_out_and_closes_the_gap(trip):
    items = [TALK, broll("C001", 2.0, 5.0, 1), broll("C002", 2.0, 5.0, 2), TALK | {"allow_repeat": True}]
    tl = build(trip, items, [line(1, 3.0), line(2, 3.0, use="skip")])
    assert [p.item for p in tl.pieces if p.clip != "C009"] == [2]
    assert [c.line for c in tl.voice] == [1]
    assert tl.pieces[-1].tl_start == sum(e.tl_dur for e in tl.elements[:-1])  # nothing left open
    assert any("line 2 skipped: item 3 left out" in n for n in tl.voice_notes)


def test_skipping_one_of_two_lines_under_a_picture_sizes_it_for_the_other(trip):
    tl = build(trip, [broll("C001", 2.0, 5.0, [1, 2])], [line(1, 3.0, use="skip"), line(2, 4.0)])
    assert tl.total_frames == LEAD + frames(4.0) + TAIL and [c.line for c in tl.voice] == [2]


def test_a_label_on_a_skipped_lines_picture_goes_with_it_and_music_still_starts(trip, tmp_path):
    items = [TALK, broll("C001", 2.0, 5.0, 1), TALK | {"allow_repeat": True}]
    labels = [{"text": "market", "at": {"item": 2}, "dur": 1.0}]
    markers = [{"at": {"item": 2}, "note": "map here"}]
    tl = build(trip, items, [line(1, 3.0, use="skip")], labels=labels, markers=markers)
    assert tl.overlays == []
    assert any("labels[1] “market”: item 2 was left out with its voiceover line" in w for w in tl.warnings)
    note = next(m for m in tl.markers if m.note == "map here")
    assert note.tl_frame == tl.pieces[-1].tl_start  # where the picture would have been


def test_a_line_shown_as_a_card_puts_its_short_text_over_the_pictures(trip):
    tl = build(trip, [TALK, broll("C001", 2.0, 5.0, 1)], [line(1, 2.2, use="card", card="¥1,200 for this")])
    assert tl.voice == []
    (ov,) = tl.overlays
    cover = tl.pieces[-1]
    assert (ov.text, ov.style, ov.tl_dur) == ("¥1,200 for this", {"preset": "card", "bg": "#000000B3"}, frames(2.2))
    assert ov.tl_start == cover.tl_start + LEAD and ov.card == 2
    assert not cover.under_voice and cover.volume_db is None  # nobody speaks: the camera sound stays


def test_a_line_that_left_the_script_takes_its_pictures_with_it(trip):
    tl = build(trip, [TALK, broll("C001", 2.0, 5.0, 7)], [line(1, 3.0, use="skip")])
    assert [p.item for p in tl.pieces] == [1]
    assert any("voiceover line 7 is not in script.md" in w for w in tl.warnings)


def test_a_script_line_without_pictures_is_a_warning(trip):
    tl = build(trip, [broll("C001", 2.0, 5.0, 1)], [line(1, 3.0), line(2, 3.0), line(3, 2.0)])
    assert any("script lines 2 and 3 have no pictures in plan.json" in w for w in tl.warnings)


def test_one_line_in_two_places_is_an_error(trip):
    items = [broll("C001", 2.0, 5.0, 1), TALK, broll("C002", 2.0, 5.0, 1)]
    with pytest.raises(BuildError, match="voiceover line 1 has pictures in two places \\(items 1 and 3\\)"):
        build(trip, items, [line(1, 3.0)])


def test_vo_without_a_script_is_an_error(trip):
    with pytest.raises(BuildError, match="there is no script.md"):
        trip.builder({"items": [broll("C001", 2.0, 5.0, 1)]}).build()


def test_a_blank_in_the_script_is_named(trip):
    tl = build(trip, [broll("C001", 2.0, 5.0, 1)], [line(1, 3.0, blanks=["[BLANK: what did it cost?]"])])
    assert any("script line 1 still has a blank to fill in: [BLANK: what did it cost?]" in w for w in tl.warnings)


# ---------------------------------------------------------------- sound, captions, the style check


def test_camera_sound_is_lowered_under_a_line_and_a_mute_stays_a_mute(trip):
    items = [
        broll("C001", 2.0, 5.0, 1),
        broll("C002", 2.0, 5.0, 1, volume_db="mute"),
        broll("C003", 2.0, 5.0, 1, volume_db=-3),
    ]
    tl = build(trip, items, [line(1, 6.0)])
    assert [p.volume_db for p in tl.pieces] == [-15.0, -96.0, -18.0]


def test_a_talking_clip_used_as_a_picture_is_not_tightened_and_its_words_are_not_captions(trip):
    items = [{"clip": "C009", "in": 0.5, "out": 4.5, "vo": 1}]
    tl = build(trip, items, [line(1, 3.0, text="We got lost again.")], captions="spoken")
    (pc,) = tl.pieces
    assert pc.tl_dur == LEAD + frames(3.0) + TAIL and pc.under_voice
    assert " ".join(c.text for c in tl.captions) == "We got lost again."


def test_captions_follow_the_script_until_there_is_a_recording(trip):
    items = [TALK, broll("C001", 2.0, 5.0, 1)]
    tl = build(trip, items, [line(1, 3.0, text="The only thing I had booked was [BLANK: what?].")], captions="spoken")
    text = " ".join(c.text for c in tl.captions)
    assert text == "so here we are The only thing I had booked was ."
    cue = tl.voice[0]
    spoken = [c for c in tl.captions if c.start >= tl.secs(cue.tl_start) - 0.01]
    assert spoken[0].start == pytest.approx(tl.secs(cue.tl_start), abs=0.02)
    assert spoken[-1].end <= tl.secs(cue.tl_start + cue.tl_dur) + 0.02


def test_captions_use_the_recordings_own_words_and_times(trip):
    said = [(0.0, 0.4, "We"), (0.5, 0.9, "got"), (1.6, 2.0, "lost"), (2.1, 2.9, "again.")]
    tl = build(trip, [broll("C001", 2.0, 5.0, 1)], [line(1, 3.0, words=said, state="recorded")], captions="spoken")
    start = tl.secs(tl.voice[0].tl_start)
    assert tl.captions[0].start == pytest.approx(start, abs=1e-6)
    assert " ".join(c.text for c in tl.captions) == "We got lost again."


def test_the_voiceover_counts_as_talking_in_the_style_check(trip):
    quiet = timeline_metrics(trip.builder({"items": [{"clip": "C001", "in": 2.0, "out": 12.0}]}).build())
    spoken = timeline_metrics(build(trip, [broll("C001", 2.0, 5.0, 1)], [line(1, 9.0)]))
    assert quiet["speech.share"] == 0
    assert spoken["speech.share"] == pytest.approx(100 * 9.0 / (9.0 + 0.7), abs=1.0)


def test_a_voiceover_line_is_not_a_stretch_without_talking(trip):
    """Narration over pictures is talking. The longest stretch without talking counted only what is
    said on camera, so a narrated sequence read as one long silence."""
    from roughcut.metrics import talk_spans

    silent = timeline_metrics(trip.builder({"items": [{"clip": "C001", "in": 2.0, "out": 12.0}]}).build())
    assert silent["speech.longest_quiet"] == pytest.approx(10.0, abs=0.1)
    narrated = timeline_metrics(build(trip, [broll("C001", 2.0, 5.0, 1)], [line(1, 9.0)]))
    assert narrated["speech.longest_quiet"] < 1.0  # not recorded yet: the whole line counts
    # A talking clip used as a picture: what is heard there is the voice, word by word.
    said = [(0.0, 0.4, "We"), (0.5, 0.9, "got"), (1.6, 2.0, "lost"), (2.1, 2.9, "again.")]
    under = build(trip, [{**TALK, "vo": 1}], [line(1, 3.0, words=said, state="recorded")])
    start = under.secs(under.voice[0].tl_start)
    assert [round(a - start, 2) for a, _ in talk_spans(under)] == [0.0, 0.5, 1.6, 2.1]


def test_music_under_a_line_is_a_bed_unless_the_plan_gives_its_level(trip, tmp_path, monkeypatch):
    from roughcut import build as build_mod

    from .conftest import media_info

    song = tmp_path / "song.wav"
    song.write_bytes(b"")
    monkeypatch.setattr(build_mod, "probe", lambda p: media_info(duration=120.0, path=str(p)))
    items = [TALK, broll("C001", 2.0, 5.0, 1), {"clip": "C002", "in": 1.0, "out": 9.0}]
    music = [
        {"file": str(song), "from": {"item": 2}, "to": {"item": 3}},
        {"file": str(song), "from": {"item": 3}},
        {"file": str(song), "from": {"item": 2}, "to": {"item": 3}, "gain_db": -12},
    ]
    tl = build(trip, items, [line(1, 4.0)], music=music)
    assert [m.gain_db for m in tl.music] == [-24.0, -18.0, -12.0]


# ---------------------------------------------------------------- the arithmetic on its own


@pytest.mark.parametrize(
    "planned, least, grow, need, want",
    [
        ([60, 60], [36, 36], [100, 100], 120, ([60, 60], 0)),
        ([60, 60], [36, 36], [100, 100], 180, ([90, 90], 0)),
        ([60, 60], [36, 36], [10, 100], 180, ([65, 115], 0)),
        ([60, 60], [36, 36], [10, 20], 180, ([70, 80], 30)),
        ([60, 60], [36, 36], [0, 0], 100, ([50, 50], 0)),
        ([60, 60], [36, 36], [0, 0], 72, ([36, 36], 0)),
        ([60, 60], [36, 36], [0, 0], 50, ([50, 0], 0)),
        ([60, 60], [36, 36], [0, 0], 20, ([20, 0], 0)),
        ([30], [30], [0], 90, ([30], 60)),
    ],
)
def test_fit(planned, least, grow, need, want):
    assert fit(planned, least, grow, need) == want


def test_fit_always_adds_up():
    import random

    rng = random.Random(7)
    for _ in range(2000):
        n = rng.randint(1, 6)
        planned = [rng.randint(1, 300) for _ in range(n)]
        least = [min(p, rng.randint(1, 60)) for p in planned]
        grow = [rng.choice([0, 0, rng.randint(0, 400)]) for _ in range(n)]
        need = rng.randint(1, 1500)
        got, short = fit(planned, least, grow, need)
        assert sum(got) + short == need and short >= 0
        assert all(0 <= g <= p + r for g, p, r in zip(got, planned, grow))
        assert got[0] > 0 and (short == 0 or got == [p + r for p, r in zip(planned, grow)])


def test_the_footage_offered_for_a_gap_is_not_what_another_line_grows_into(trip):
    """Line 1 runs out of picture; line 2's picture then grows over C001 10–16. That stretch is
    taken, so it is not offered as a fix for line 1."""
    items = [broll("C001", 5.0, 7.0, 1, room=[4.0, 8.0]), TALK, broll("C001", 10.0, 11.0, 2, room=[10.0, 16.0])]
    tl = build(trip, items, [line(1, 9.0), line(2, 5.0)])
    warning = next(w for w in tl.warnings if "voiceover line 1 needs" in w)
    second = next(p for p in tl.pieces if p.item == 3)
    assert second.src_out > 15.0
    assert "C001 8.0–10.0" in warning and "C001 0.0–4.0" in warning
    assert "C001 8.0–20.0" not in warning and "C001 11.0" not in warning
