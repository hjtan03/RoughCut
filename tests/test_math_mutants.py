"""Exact statements of the frame and cut rules, one boundary at a time: which rate a measured rate
is, where the voice really stops after a word, which "um" counts as said, where a camera cut
splits a range, and which source frame each edge lands on. Each test gives the rule in its name
and pins it with numbers a one-frame or ten-millisecond slip would change."""

from __future__ import annotations

from fractions import Fraction

import pytest

from roughcut import timebase as tb
from roughcut.build import Builder, FillerCheck, Piece, Timeline
from roughcut.config import Settings
from roughcut.transcribe import Word

from .conftest import FakeProject, features, words_from

F = Fraction
NTSC = F(30000, 1001)
NTSC60 = F(60000, 1001)


def rig(fake, words, duration=8.0, **kw):
    """A builder with one clip, ready for a single rule to be asked of it directly."""
    fake.add("C001", duration, words, **kw)
    b = fake.builder({"items": [{"clip": "C001", "in": 0.0, "out": duration}]})
    b.tl = Timeline(title="t", rate=NTSC, width=1920, height=1080)
    return b


def parts(fake, b):
    return b.plan.items[0], fake.project.sources[0], fake.analyses["C001"], fake.audio["C001"]


def said(text, start, end, prob=0.95):
    return Word(text=text, start=start, end=end, prob=prob)


@pytest.fixture
def fresh(tmp_path):
    """Another empty project, for a test that asks more than one clip the same question."""
    made = []

    def make(settings: Settings | None = None) -> FakeProject:
        made.append(settings)
        return FakeProject(tmp_path / f"w{len(made)}", settings)

    return make


# ------------------------------------------------------------------------------- rates


def test_the_standard_rates_are_exactly_the_ones_cameras_record_at():
    assert tb.STANDARD_RATES == (
        F(24000, 1001),
        F(24),
        F(25),
        F(30000, 1001),
        F(30),
        F(48),
        F(50),
        F(60000, 1001),
        F(60),
        F(100),
        F(120000, 1001),
        F(120),
        F(240),
    )


@pytest.mark.parametrize(
    "measured,rate",
    [
        (24.0, F(24)),
        (23.99, F(24)),
        (47.98, F(48)),
        (50.02, F(50)),
        (60.0, F(60)),
        (59.99, F(60)),
        (100.0, F(100)),
        (120.0, F(120)),
        (239.9, F(240)),
    ],
)
def test_whole_number_rates_snap_to_themselves_not_to_a_neighbour(measured, rate):
    assert tb.snap_rate(measured) == rate


def test_snap_tolerance_includes_its_limit_and_nothing_beyond():
    assert tb.snap_rate(33, tolerance=0.1) == F(30)  # exactly 10% off 30
    assert tb.snap_rate(33, tolerance=0.09) == F(33)


def test_a_rate_that_is_not_standard_is_reduced_to_a_denominator_of_at_most_1001():
    assert tb.snap_rate(F(12347, 1002)) == F(7110, 577)


@pytest.mark.parametrize(
    "text,rate",
    [
        ("0", None),
        ("0/1", None),
        ("-30/1", None),
        ("30/-1", None),
        ("1", F(1)),
        ("1/2", F(1, 2)),
        ("60/1.0", F(60)),
        ("60/2.0", F(30)),
        ("1/2/3", None),
    ],
)
def test_rates_are_positive_and_may_be_written_with_decimals(text, rate):
    assert tb.parse_rate(text) == rate


def test_a_decimal_over_one_is_still_a_rate():
    assert tb.snap_rate(tb.parse_rate("29.97/1")) == NTSC


# ------------------------------------------------------------------------------- timecode


@pytest.mark.parametrize("tc", ["01:00:00;00", "01:00:00,00", "01:00:00.00"])
def test_semicolon_comma_and_full_stop_before_the_frames_all_mean_drop_frame(tc):
    assert tb.timecode_to_frames(tc, NTSC) == 107892


def test_drop_frame_only_exists_at_29_97_and_59_94():
    assert tb.timecode_to_frames("00:01:00;02", F(25)) == 1502
    assert tb.timecode_to_frames("00:01:00;02", F(24000, 1001)) == 1442
    assert tb.timecode_to_frames("00:01:00;02", F(30)) == 1802


def test_59_94_drops_four_frame_numbers_a_minute_except_every_tenth():
    assert tb.frames_to_timecode(3599, NTSC60, drop_frame=True) == "00:00:59;59"
    assert tb.frames_to_timecode(3600, NTSC60, drop_frame=True) == "00:01:00;04"
    assert tb.timecode_to_frames("00:01:00;04", NTSC60) == 3600
    assert tb.frames_to_timecode(35964, NTSC60, drop_frame=True) == "00:10:00;00"
    assert tb.timecode_to_frames("00:10:00;00", NTSC60) == 35964
    assert tb.frames_to_timecode(35964 + 3600, NTSC60, drop_frame=True) == "00:11:00;04"


def test_29_97_minute_boundaries_show_the_right_numbers():
    shown = [
        tb.frames_to_timecode(f, NTSC, drop_frame=True) for f in (1799, 1800, 1801, 3597, 3598, 17981, 17982, 17983)
    ]
    assert shown == [
        "00:00:59;29",
        "00:01:00;02",
        "00:01:00;03",
        "00:01:59;29",
        "00:02:00;02",
        "00:09:59;29",
        "00:10:00;00",
        "00:10:00;01",
    ]
    assert tb.frames_to_timecode(107892, NTSC, drop_frame=True) == "01:00:00;00"
    assert tb.frames_to_timecode(107892, NTSC) == "00:59:56:12"


def test_non_drop_timecode_counts_frames_at_the_nominal_rate():
    assert tb.frames_to_timecode(0, F(25)) == "00:00:00:00"
    assert tb.frames_to_timecode(90000 + 1500 + 25 + 7, F(25)) == "01:01:01:07"
    assert tb.frames_to_timecode(86399 * 24 + 23, F(24000, 1001)) == "23:59:59:23"
    assert tb.timecode_to_frames("01:01:01:07", F(25)) == 91532
    assert tb.nominal_fps(F(24000, 1001)) == 24 and tb.nominal_fps(NTSC60) == 60


def test_hundredths_of_a_second_are_not_read_as_frames():
    """ "00:01:23.12" is 83.12 s whatever the frame rate; only hh:mm:ss:ff (or ;ff) counts frames."""
    assert tb.parse_time("00:01:23.12", F(25)) == pytest.approx(83.12)
    assert tb.parse_time("00:01:23:12", F(25)) == pytest.approx(83.48)
    assert tb.parse_time("00:01:23;12", F(25)) == pytest.approx(83.48)
    with pytest.raises(ValueError) as e:
        tb.parse_time("00:01:23;12")
    assert str(e.value) == "a frame-based timecode needs a frame rate"


def test_seconds_round_to_the_nearest_frame_exactly_or_through_a_float():
    assert tb.seconds_to_frames(F(1001, 30000) * 7, NTSC) == 7
    assert tb.seconds_to_frames(F(1, 60), F(30)) == 0 and tb.seconds_to_frames(F(1, 59), F(30)) == 1
    assert tb.seconds_to_frames(0.049, F(30)) == 1 and tb.seconds_to_frames(0.0166, F(30)) == 0
    assert tb.frames_to_seconds(7, NTSC) == F(7007, 30000)
    assert tb.fcp_time(F(7007, 30000)) == "7007/30000s" and tb.fcp_time(F(30, 15)) == "2s"
    assert tb.is_drop_frame_rate(NTSC) and not tb.is_drop_frame_rate(F(30))


# ------------------------------------------------------------------------------- where the voice stops

THR = -42.0  # the quiet threshold of the test features: talking at -20 dB, room at -60 dB


def test_the_voice_is_followed_past_the_end_of_a_word_to_the_first_quiet_frame():
    """The recogniser ends "today" at 2.00 s but the voice goes on to 2.15 s: that is where the
    word really ends. Four quiet frames (40 ms) in a row are what counts as quiet."""
    feat = features(6.0, [(1.0, 2.15)])
    assert Builder._speech_end(feat, 2.0, THR) == pytest.approx(2.15, abs=1e-9)
    assert Builder._speech_end(feat, 2.15, THR) == pytest.approx(2.15, abs=1e-9)  # already quiet: stays
    feat.voice_db[216] = -20.0  # a 10 ms click after three quiet frames starts the count again
    assert Builder._speech_end(feat, 2.0, THR) == pytest.approx(2.17, abs=1e-9)


def test_the_voice_is_followed_for_at_most_300_ms_after_a_word():
    feat = features(6.0, [(1.0, 3.0)])
    assert Builder._speech_end(feat, 2.0, THR) == pytest.approx(2.3, abs=1e-9)
    late = features(6.0, [(1.0, 2.27)])  # the fourth quiet frame would be the 300 ms mark itself
    assert Builder._speech_end(late, 2.0, THR) == pytest.approx(2.3, abs=1e-9)
    assert Builder._speech_end(late, 2.0, THR, max_ext=0.5) == pytest.approx(2.27, abs=1e-9)


def test_a_frame_exactly_at_the_threshold_is_quiet():
    feat = features(6.0, [(1.0, 2.15), (2.6, 3.2)], quiet_db=THR)
    assert Builder._speech_end(feat, 2.0, THR) == pytest.approx(2.15, abs=1e-9)
    assert Builder._speech_start(feat, 2.7, THR) == pytest.approx(2.6, abs=1e-9)


def test_the_voice_is_followed_back_before_the_start_of_a_word_to_where_it_begins():
    """The recogniser starts "the" at 2.50 s but the voice began at 2.35 s."""
    feat = features(6.0, [(2.35, 3.0)])
    assert Builder._speech_start(feat, 2.5, THR) == pytest.approx(2.35, abs=1e-9)
    assert Builder._speech_start(feat, 2.35, THR) == pytest.approx(2.35, abs=1e-9)
    assert Builder._speech_start(feat, 2.34, THR) == pytest.approx(2.35, abs=1e-9)  # from the quiet just before it
    feat.voice_db[231] = -20.0
    assert Builder._speech_start(feat, 2.5, THR) == pytest.approx(2.31, abs=1e-9)


def test_the_voice_is_followed_back_for_at_most_300_ms_before_a_word():
    feat = features(6.0, [(1.0, 3.0)])
    assert Builder._speech_start(feat, 2.5, THR) == pytest.approx(2.2, abs=1e-9)
    early = features(6.0, [(2.24, 3.0)])  # the fourth quiet frame would be the 300 ms mark itself
    assert Builder._speech_start(early, 2.5, THR) == pytest.approx(2.2, abs=1e-9)
    assert Builder._speech_start(early, 2.5, THR, max_ext=0.5) == pytest.approx(2.24, abs=1e-9)


def test_pause_is_measured_from_where_the_voice_stops_not_from_the_word_times(fake):
    """ "today" trails on 0.15 s past its word time and "we" starts 0.1 s before its own: the cut
    keeps its 0.12 s breath clear of the sound, not of the transcript."""
    words = words_from([(1.0, 1.5, "so"), (1.55, 2.0, "today"), (3.5, 4.0, "we"), (4.05, 4.5, "go")])
    b = rig(fake, words, speech_spans=[(1.0, 1.5), (1.55, 2.15), (3.4, 4.0), (4.05, 4.5)])
    kept = b._tighten(*parts(fake, b), 0.95, 4.6)
    assert [(round(a, 2), round(z, 2)) for a, z in kept] == [(0.95, 2.27), (3.28, 4.6)]
    assert [(round(r.start, 2), round(r.end, 2), r.reason) for r in b.tl.removed] == [(2.27, 3.28, "1.2s pause")]


# ------------------------------------------------------------------------------- which "um" was said


def _um(fake, voiced, prob=0.2):
    """so today (um) we go: "um" at 2.10-2.30 s, with voice in the 10 ms frames `voiced` names."""
    words = [said("so", 1.0, 1.5), said("today", 1.55, 1.9), said("um", 2.10, 2.30, prob), said("we", 2.6, 3.0)]
    b = rig(fake, words, speech_spans=[(1.0, 1.5), (1.55, 1.9), (2.6, 3.0)])
    for first, end in voiced:
        fake.audio["C001"].voice_db[first:end] = -20.0
    return b._is_filler(words[2], fake.audio["C001"])


@pytest.mark.parametrize(
    "voiced,is_said",
    [
        ([(214, 226)], True),  # 120 ms of voice under the word: the shortest "uh" there is
        ([(214, 225)], False),  # 110 ms: a click
        ([(200, 212)], True),  # word times are loose: up to 100 ms before the word counts ...
        ([(229, 241)], True),  # ... and up to 100 ms after it
        ([(195, 207)], False),  # further out than that is somebody else's sound
        ([(234, 246)], False),
        ([], False),  # nothing but the words either side, 200 ms away
    ],
)
def test_low_confidence_um_counts_only_with_120_ms_of_voice_within_100_ms_of_it(fake, voiced, is_said):
    assert _um(fake, voiced) is is_said


def test_confidence_decides_alone_at_or_above_the_limit(fake, fresh):
    assert _um(fake, [], prob=0.5) is True
    assert _um(fresh(), [], prob=0.49) is False


def test_only_words_on_the_filler_list_are_ever_fillers(fake):
    b = rig(fake, [said("Um,", 1.0, 1.3), said("umbrella", 1.4, 1.9), said("UH", 2.0, 2.2), said("so", 2.3, 2.6)])
    assert [b._is_filler(w) for w in fake.analyses["C001"].words] == [True, False, True, False]


# ------------------------------------------------------------------------------- a word longer than its letters


def test_a_word_is_stretched_at_two_and_a_half_times_the_usual_time_per_letter(fresh):
    usual = [said("ab", t, t + 0.5) for t in (0.0, 0.5, 1.0, 1.5, 6.0)]  # 0.25 s a letter
    b = rig(fresh(), usual + [said("ef", 2.0, 3.25), said("gh", 4.0, 5.125)])
    a = b._analysis["C001"]
    assert b._stretched(a.words[5], a) is True  # 0.625 s a letter: exactly 2.5 times
    assert b._stretched(a.words[6], a) is False  # 0.5625 s a letter


def test_a_word_under_600_ms_is_never_stretched_and_one_of_600_ms_can_be(fresh):
    fast = [said("abcd", 1.0, 1.25), said("efgh", 1.25, 1.5), said("ijkl", 1.5, 1.75)]
    b = rig(fresh(), [said("I", 0.0, 0.6), *fast, said("a", 2.0, 2.59)])
    a = b._analysis["C001"]
    assert b._stretched(a.words[0], a) is True
    assert b._stretched(a.words[4], a) is False


def test_the_usual_time_per_letter_is_the_median_of_the_words_that_have_a_length(fresh):
    quick = [said("ab", t, t + 0.25) for t in (0.0, 0.25, 0.5)]  # 0.125 s a letter
    slow = [said("a", t, t + 0.5) for t in (1.0, 1.5)]  # 0.5 s a letter
    b = rig(fresh(), quick + slow + [said("I", 3.0, 4.0)])
    a = b._analysis["C001"]
    assert b._stretched(a.words[5], a) is False  # the median is 0.5 s a letter: 1 s is only twice that

    # Words the recogniser gave no length to say nothing about how fast this speaker talks.
    empty = [said("x", 5.0, 5.0) for _ in range(4)]
    b = rig(fresh(), [said("ab", 0.0, 0.5), said("cd", 0.5, 1.0), said("abcdef", 10.0, 10.75), *empty], duration=12.0)
    a = b._analysis["C001"]
    assert b._stretched(a.words[2], a) is False  # 0.125 s a letter against a usual 0.25


# ------------------------------------------------------------------------------- hums no word accounts for


def _hums(fake, words, hums, r0=0.5, r1=7.5):
    b = rig(fake, words)
    fake.analyses["C001"].hums = [(s, e, 120.0) for s, e in hums]
    return b, b._heard_fillers(fake.project.sources[0], fake.analyses["C001"], r0, r1)


PLAIN = [("so", 1.0, 1.5), ("today", 4.0, 4.5)]


def test_every_free_hum_inside_the_range_is_returned_and_those_outside_are_not(fake):
    words = [said(*w) for w in PLAIN]
    b, free = _hums(fake, words, [(0.1, 0.4), (2.0, 2.3), (2.5, 2.8), (5.0, 5.3)], r0=1.0, r1=4.6)
    assert free == [(2.0, 2.3), (2.5, 2.8)]


@pytest.mark.parametrize(
    "hum,r0,r1,free",
    [
        ((1.99, 2.3), 2.0, 4.6, True),  # may start a hundredth before the range ...
        ((1.5, 2.3), 2.0, 4.6, False),  # ... but not half a second before it
        ((3.0, 3.31), 1.0, 3.3, True),  # and the same at the far end
        ((3.0, 3.8), 1.0, 3.3, False),
    ],
)
def test_a_hum_belongs_to_a_range_only_if_it_lies_inside_it(fake, hum, r0, r1, free):
    _, got = _hums(fake, [said(*w) for w in PLAIN], [hum], r0=r0, r1=r1)
    assert got == ([hum] if free else [])


def test_a_word_owns_a_hum_only_if_they_overlap_by_more_than_50_ms(fake):
    words = [said("a", 0.0, 0.05), said("so", 1.0, 1.5), said("today", 4.0, 4.5)]
    _, free = _hums(fake, words, [(0.0, 0.4), (1.4, 1.8)], r0=0.0)
    assert free == [(0.0, 0.4)]  # 50 ms under "a": free. 100 ms under "so": that word's vowel.


@pytest.mark.parametrize(
    "hum,free",
    [
        ((2.0, 2.3), False),  # right under the transcribed "um"
        ((2.5, 2.9), False),  # starts 0.2 s after it: the tail of the same um
        ((2.56, 2.9), True),  # starts 0.26 s after: only 40 ms inside the 0.3 s margin
        ((1.3, 1.8), False),  # ends 0.2 s before it
        ((1.3, 1.74), True),
        ((3.0, 3.4), True),  # a second, separate hum 0.7 s later
        ((0.9, 1.3), True),
    ],
)
def test_a_hum_within_300_ms_of_a_transcribed_um_is_that_um(fake, hum, free):
    words = [said("so", 0.2, 0.6), said("um", 2.0, 2.3), said("today", 4.0, 4.5)]
    _, got = _hums(fake, words, [hum], r0=0.0)
    assert got == ([hum] if free else [])


SLOW = [("so", 1.0, 1.45), ("today", 1.5, 2.0), ("I", 2.3, 3.1), ("think", 3.1, 3.6)]


@pytest.mark.parametrize(
    "r0,r1", [(0.8, 2.2), (2.9, 3.8), (0.5, 2.3)], ids=["before", "from-its-end", "up-to-its-start"]
)
def test_a_possible_filler_outside_the_range_is_not_noted(fake, r0, r1):
    b, free = _hums(fake, [said(*w) for w in SLOW], [(2.3, 2.9)], r0=r0, r1=r1)
    assert free == [] and b.tl.filler_checks == []


def test_a_possible_filler_inside_the_range_is_noted_but_never_returned_for_cutting(fake):
    b, free = _hums(fake, [said(*w) for w in SLOW], [(2.3, 2.9)], r0=0.8, r1=3.8)
    assert free == [] and b.tl.filler_checks == [FillerCheck("C001", 2.3, 2.9, "I")]


def test_each_slow_word_gets_its_own_note_even_a_second_apart(fake):
    words = [said(*w) for w in SLOW[:3]] + [said("a", 3.2, 4.0), said("think", 4.0, 4.5), said("so", 4.5, 4.95)]
    b, _ = _hums(fake, words, [(2.3, 2.9), (3.2, 3.8)])
    assert b.tl.filler_checks == [FillerCheck("C001", 2.3, 2.9, "I"), FillerCheck("C001", 3.2, 3.8, "a")]


def test_a_hum_starting_exactly_100_ms_into_a_slow_word_still_counts_as_at_its_edge(fake):
    fast = [said("abcd", 1.0, 1.25), said("efgh", 1.25, 1.5), said("ijkl", 1.5, 1.75)]
    b, _ = _hums(fake, [said("I", 0.0, 0.8), *fast], [(0.1, 0.5)], r0=0.0)
    assert b.tl.filler_checks == [FillerCheck("C001", 0.1, 0.5, "I")]


def test_removed_fillers_are_listed_by_what_was_said_or_heard_joined_with_a_plus():
    assert Builder._filler_reason([(1.0, 1.2, "Um,")]) == "filler Um,"
    assert (
        Builder._filler_reason([(1.0, 1.2, "Um,"), (25.17, 25.53, ""), (26.0, 26.2, "uh")])
        == "filler Um, + (heard 25.17–25.53s, no word) + uh"
    )


# ------------------------------------------------------------------------------- camera cuts in a range


def _split(fake, cuts, tin, tout):
    b = rig(fake, [], duration=20.0, cuts=cuts)
    item, _src, a, _feat = parts(fake, b)
    return b._split_at_cuts(item, a, tin, tout), b.tl.warnings


def test_a_range_with_no_cut_in_it_is_one_shot_and_says_nothing(fake):
    assert _split(fake, [5.0], 6.0, 9.0) == ([(6.0, 9.0)], [])


def test_a_range_is_split_at_every_cut_and_says_where(fake):
    ranges, warnings = _split(fake, [5.0, 9.0], 2.0, 12.0)
    assert ranges == [(2.0, 5.0), (5.0, 9.0), (9.0, 12.0)]
    assert warnings == ["item 1: range crosses 2 camera cut(s) at 5.00s, 9.00s; split into 3 shots"]


@pytest.mark.parametrize(
    "tin,tout,ranges",
    [
        (4.9, 8.0, [(5.0, 8.0)]),  # 0.1 s of the shot before, at the head: trimmed off
        (2.0, 5.1, [(2.0, 5.0)]),  # 0.1 s of the shot after, at the tail
        (5.0, 8.0, [(5.0, 8.0)]),  # starting exactly on the cut
        (2.0, 5.0, [(2.0, 5.0)]),  # ending exactly on it
    ],
)
def test_a_sliver_of_the_neighbouring_shot_is_trimmed_without_comment(fake, tin, tout, ranges):
    assert _split(fake, [5.0], tin, tout) == (ranges, [])


def test_a_flash_between_two_close_cuts_is_dropped_and_the_shots_around_it_kept(fake):
    ranges, warnings = _split(fake, [5.0, 5.1], 4.0, 8.0)
    assert ranges == [(4.0, 5.0), (5.1, 8.0)]
    assert warnings == [
        "item 1: dropped a 0.10s sliver at 5.00s (camera cut inside the range)",
        "item 1: range crosses 2 camera cut(s) at 5.00s, 5.10s; split into 2 shots",
    ]


def test_a_range_that_is_slivers_on_both_sides_of_a_cut_leaves_nothing(fake):
    ranges, warnings = _split(fake, [5.0], 4.9, 5.15)
    assert ranges == []
    assert warnings == [
        "item 1: dropped a 0.10s sliver at 4.90s (camera cut inside the range)",
        "item 1: dropped a 0.15s sliver at 5.00s (camera cut inside the range)",
    ]


def test_a_shot_of_exactly_200_ms_is_kept_and_a_shorter_one_is_not(fake, fresh):
    assert _split(fake, [], 0.0, 0.2)[0] == [(0.0, 0.2)]
    assert _split(fresh(), [], 0.0, 0.19)[0] == []


def test_the_sliver_setting_widens_what_is_dropped_but_never_below_200_ms(fake, fresh):
    assert _split(fresh(Settings(sliver=0.5)), [5.0, 5.4], 2.0, 8.0)[0] == [(2.0, 5.0), (5.4, 8.0)]
    assert _split(fresh(Settings(sliver=0.05)), [5.0, 5.4], 2.0, 8.0)[0] == [(2.0, 5.0), (5.0, 5.4), (5.4, 8.0)]
    assert _split(fresh(Settings(sliver=0.05)), [5.0, 5.1], 2.0, 8.0)[0] == [(2.0, 5.0), (5.1, 8.0)]


# ------------------------------------------------------------------------------- source frames


def _one(fake, tin, tout, cuts=(), duration=20.0, rate="25", fps=None):
    fake.add("C001", duration, [], cuts=list(cuts), rate=rate)
    plan = {"items": [{"clip": "C001", "in": tin, "out": tout, "snap": False}]}
    if fps:
        plan["timeline"] = {"fps": fps}
    tl = fake.builder(plan).build()
    return [(p.src_in_f, p.tl_dur) for p in tl.pieces]


def test_a_piece_can_run_to_the_last_frame_of_the_file_and_no_further(fake):
    assert _one(fake, 18.0, 20.0) == [(450, 50)]  # 500 frames: 450..499


def test_a_file_that_ends_part_way_through_a_frame_stops_on_its_last_whole_frame(fake):
    assert _one(fake, 18.0, 19.99, duration=19.99) == [(450, 49)]  # 499.75 frames: the piece is 450..498


@pytest.mark.parametrize("tin,frame", [(5.0, 125), (5.04, 125), (5.08, 127), (5.2, 130)])
def test_an_in_point_within_a_frame_after_a_cut_goes_on_the_cut(fake, tin, frame):
    assert _one(fake, tin, 8.0, cuts=[5.0]) == [(frame, 200 - frame)]


@pytest.mark.parametrize("tout,frame", [(5.0, 125), (4.96, 125), (4.92, 123), (4.8, 120)])
def test_an_out_point_within_a_frame_before_a_cut_goes_on_the_cut(fake, tout, frame):
    assert _one(fake, 2.0, tout, cuts=[5.0]) == [(50, frame - 50)]


def test_a_piece_is_never_shorter_than_one_frame_whatever_it_is_handed(fake):
    b = rig(fake, [], duration=20.0, rate="25")
    b.tl.rate = F(25)
    src = fake.project.sources[0]
    b.tl.elements = [
        Piece(item=1, clip="C001", src=src, src_in=1.0, src_out=1.0),
        Piece(item=1, clip="C001", src=src, src_in=2.0, src_out=1.5),
    ]
    b._quantise(b.tl)
    assert [(p.src_in_f, p.tl_start, p.tl_dur) for p in b.tl.elements] == [(25, 0, 1), (50, 1, 1)]
    assert [(p.src_in, p.src_out) for p in b.tl.elements] == [(1.0, 1.04), (2.0, 2.04)]


def test_source_frames_are_counted_at_the_clip_rate_and_length_at_the_timeline_rate(fake, fresh):
    """A 50 fps clip on a 25 fps timeline: 2 s is 100 source frames and 50 timeline frames."""
    assert _one(fake, 1.0, 3.0, rate="50", fps="25") == [(50, 50)]
    assert _one(fresh(), 1.0, 3.0, rate="25", fps="50") == [(25, 100)]
    assert _one(fresh(), 19.0, 20.0, rate="25", fps="50") == [(475, 50)]  # to the end: 25 frames = 50
    assert _one(fresh(), 1.0, 3.0, rate="24000/1001", fps="29.97") == [(24, 60)]
    # The last second of a 25 fps file is 29.97 frames of a 29.97 timeline: 29, since 30 would run past the end.
    assert _one(fresh(), 19.0, 20.0, rate="25", fps="29.97") == [(475, 29)]


# ------------------------------------------------------------------------------- snapping in and out points
#
# The test features are flat: -20 dB under every word, -60 dB elsewhere. On flat quiet the "quietest
# frame" is the middle of the window searched, so each result below gives away both ends of the window.


def _snap(fake, words, tin, tout, shots=True, dip=None, **kw):
    b = rig(fake, [said(*w) for w in words], duration=kw.pop("duration", 30.0), **kw)
    item, src, a, feat = parts(fake, b)
    if not shots:
        a.shots = []
    if dip is not None:
        feat.voice_db[dip : dip + 3] = -96.0
    tin, tout = b._snap_edges(item, src, a, feat, tin, tout)
    return round(tin, 4), round(tout, 4), b.tl.warnings


FAR = 20.0  # an edge nowhere near any word: left where it is


def test_an_edge_more_than_a_second_from_any_word_is_left_exactly_where_it_was_put(fake):
    assert _snap(fake, [("hello", 3.0, 3.5)], 1.497, 4.503) == (1.497, 4.503, [])


def test_an_edge_within_a_second_of_a_word_moves_to_the_middle_of_the_quiet_around_it(fake):
    assert _snap(fake, [("hello", 3.0, 3.5)], 2.104, 4.404) == (2.1, 4.4, [])


@pytest.mark.parametrize("shots", [True, False], ids=["one-shot", "no-shots-known"])
def test_the_search_for_quiet_starts_at_the_start_of_the_clip_when_no_word_comes_before(fake, shots):
    # 0.3 s -> window 0.0 to 0.4 (0.1 s is kept before "hello" at 0.5 s) -> its middle
    assert _snap(fake, [("hello", 0.5, 1.0)], 0.3, FAR, shots=shots)[0] == 0.2


FOUR = [("a", 1.0, 1.5), ("b", 2.0, 2.5), ("c", 3.5, 3.9), ("d", 5.0, 5.5)]


def test_the_quiet_searched_is_between_the_nearest_word_before_and_the_nearest_after(fake):
    tin, tout, warnings = _snap(fake, FOUR, 2.7, 3.3)
    assert (tin, tout, warnings) == (2.75, 3.25, [])  # 2.5 to 3.0, and 3.0 to 3.5: never across "b" or "c"


TIGHT = [("alpha", 1.0, 1.9), ("bravo", 2.0, 2.5), ("charlie", 3.5, 3.9)]


def test_an_edge_exactly_on_a_word_boundary_belongs_to_the_gap_not_the_word(fake, fresh):
    """In on the first frame of "charlie": the cut goes into the quiet before it, keeping 0.1 s.
    Out on the last frame of "bravo": into the quiet after it, keeping at least 0.15 s."""
    assert _snap(fake, TIGHT, 3.5, FAR) == (3.3, FAR, [])
    assert _snap(fresh(), TIGHT, 0.0, 2.5) == (0.0, 2.72, [])
    # and in a gap of only 0.1 s, half the gap is kept on the word's side
    assert _snap(fresh(), TIGHT, 2.0, FAR) == (1.92, FAR, [])
    assert _snap(fresh(), TIGHT, 0.0, 1.9) == (0.0, 1.97, [])


LONG = [("alpha", 1.0, 1.9), ("bravo", 2.0, 3.0), ("charlie", 3.1, 3.5)]


@pytest.mark.parametrize("edge", ["in", "out"])
@pytest.mark.parametrize("t,moved,side", [(2.5, 1.95, "before"), (2.51, 3.05, "after")])
def test_an_edge_inside_a_word_moves_to_the_nearer_side_and_dead_centre_goes_before(fake, edge, t, moved, side):
    got = _snap(fake, LONG, t, FAR) if edge == "in" else _snap(fake, LONG, 0.0, t)
    assert got[0 if edge == "in" else 1] == moved
    assert got[2] == [f'item 1: {edge} point {t:.2f}s was inside "bravo"; moved to {moved:.2f}s ({side} the word)']


def test_an_edge_moved_out_of_a_word_stays_within_300_ms_of_it(fake, fresh):
    alone = [("alpha", 1.0, 1.5), ("bravo", 2.0, 3.0), ("charlie", 4.0, 4.5)]
    assert _snap(fake, alone, 2.2, FAR)[0] == 1.85  # the middle of 1.7 to 2.0
    assert _snap(fresh(), alone, 2.8, FAR)[0] == 3.15


GAPS = [("a", 1.0, 1.9), ("b", 2.0, 2.5), ("c", 4.0, 4.5)]


@pytest.mark.parametrize(
    "t,moved",
    [
        (3.85, 3.72),  # 0.15 s before "c": window 3.55 to 3.9, a tenth of a second kept before the word
        (3.7, 3.65),  # 0.3 s before: still close enough for the breath to be protected (3.4 to 3.9)
        (1.95, 1.92),  # in a 0.1 s gap: half of it is kept (1.9 to 1.95)
        (2.65, 2.72),  # just after "b": nothing to protect on that side for an in point (2.5 to 2.95)
    ],
)
def test_an_in_point_keeps_a_breath_before_the_word_that_follows(fake, t, moved):
    assert _snap(fake, GAPS, t, FAR) == (moved, FAR, [])


@pytest.mark.parametrize(
    "t,moved",
    [
        (2.65, 2.81),  # 0.15 s after "b": window 2.68 to 2.95, 0.18 s kept after the word
        (2.8, 2.89),  # 0.3 s after: still protected (2.68 to 3.1)
        (1.95, 1.97),  # in a 0.1 s gap: half of it is kept (1.95 to 2.0)
        (3.85, 3.77),  # just before "c": nothing to protect on that side for an out point (3.55 to 4.0)
    ],
)
def test_an_out_point_keeps_a_tail_after_the_word_before_it(fake, t, moved):
    assert _snap(fake, GAPS, 0.0, t) == (0.0, moved, [])


ACROSS = [("a", 4.2, 4.8), ("b", 5.6, 6.0)]  # with a camera cut at 5.0 s


def test_an_edge_on_a_camera_cut_is_snapped_inside_its_own_shot(fake, fresh):
    """An out point on the cut belongs to the shot that ends there; an in point on it, to the shot
    that starts there. Neither may slide across."""
    assert _snap(fake, ACROSS, 2.0, 5.0, cuts=[5.0])[1] == 4.99
    assert _snap(fresh(), ACROSS, 5.0, FAR, cuts=[5.0])[0] == 5.15


def test_an_out_point_is_searched_in_the_shot_it_is_in_not_an_earlier_one(fake, fresh):
    assert _snap(fake, ACROSS, 2.0, 5.5, cuts=[5.0])[1] == 5.4
    assert _snap(fresh(), [("a", 0.2, 0.5)], 0.0, 0.6, cuts=[0.8])[1] == 0.74


def test_in_and_out_that_snap_to_the_same_frame_become_half_a_second(fake, fresh):
    """Both edges fall into the same dip in a pause; a piece of no length would be dropped."""
    pause = [("a", 1.0, 1.5), ("c", 3.0, 3.5)]
    assert _snap(fake, pause, 2.0, 2.1, dip=204) == (2.05, 2.55, [])
    assert _snap(fresh(), pause[:1], 2.0, 2.1, dip=204, duration=2.3) == (2.05, 2.3, [])  # or to the end


# ------------------------------------------------------------------------------- what tightening removes


def _tight(fake, words, r0, r1, hums=(), **kw):
    b = rig(fake, [said(*w) for w in words], duration=30.0, **kw)
    fake.analyses["C001"].hums = [(s, e, 120.0) for s, e in hums]
    kept = b._tighten(*parts(fake, b), r0, r1)
    return (
        [(round(a, 2), round(z, 2)) for a, z in kept],
        [(round(r.start, 2), round(r.end, 2), r.reason) for r in b.tl.removed],
    )


def _tight_with(fake, words, r0, r1, edit, **kw):
    """The same, after `edit(voice_db, total_db)` has shaped the sound."""
    b = rig(fake, [said(*w) for w in words], duration=30.0, **kw)
    feat = fake.audio["C001"]
    edit(feat.voice_db, feat.total_db)
    kept = b._tighten(*parts(fake, b), r0, r1)
    return (
        [(round(a, 2), round(z, 2)) for a, z in kept],
        [(round(r.start, 2), round(r.end, 2), r.reason) for r in b.tl.removed],
    )


def test_a_word_that_only_touches_the_range_by_a_hundredth_is_not_in_it(fake):
    """ "lost" ends 10 ms after the in point and "go" starts 10 ms before the out point: neither
    is talking in this range, so the dead air runs right up to both ends."""
    words = [("lost", 0.5, 1.01), ("so", 2.0, 2.4), ("today", 2.45, 2.9), ("go", 4.49, 5.0)]
    assert _tight(fake, words, 1.0, 4.5) == (
        [(1.9, 3.08)],
        [(1.0, 1.9, "dead air before first word"), (3.08, 4.5, "dead air after last word")],
    )


def test_a_word_that_starts_before_the_range_but_is_mostly_in_it_is_talking(fake):
    assert _tight(fake, [("so", 1.0, 1.5), ("today", 3.0, 3.5)], 0.9, 3.6) == (
        [(0.9, 1.62), (2.88, 3.6)],
        [(1.62, 2.88, "1.5s pause")],
    )


@pytest.mark.parametrize(
    "loud,r0,r1,kept,gone",
    [
        ([(1.0, 2.0), (4.0, 4.5)], 2.0, 6.0, (3.75, 4.85), [(2.0, 3.75, "before"), (4.85, 6.0, "after")]),
        ([(3.0, 3.5), (5.0, 6.0)], 2.0, 5.0, (2.75, 3.85), [(2.0, 2.75, "before"), (3.85, 5.0, "after")]),
        ([(5.0, 5.8)], 2.0, 6.0, (4.75, 6.0), [(2.0, 4.75, "before")]),
        ([(1.5, 2.4)], 1.0, 3.0, (1.0, 3.0), []),  # exactly a quarter second of air each side: not worth a cut
    ],
    ids=["one-ended-as-the-range-began", "one-starts-as-the-range-ends", "runs-to-the-end", "quarter-second"],
)
def test_only_reactions_inside_a_wordless_range_are_kept_with_their_air(fake, loud, r0, r1, kept, gone):
    assert _tight(fake, [], r0, r1, loud=loud) == (
        [kept],
        [(a, z, f"dead air {side} a reaction") for a, z, side in gone],
    )


@pytest.mark.parametrize("level,cut", [(-26.5, True), (-25.5, False)])
def test_sound_in_a_pause_is_a_reaction_only_within_6_db_of_the_talking(fake, level, cut):
    def noise(_voice, total):
        total[160:290] = level  # talking is at -20 dB

    kept, gone = _tight_with(fake, [("so", 1.0, 1.5), ("we", 3.0, 3.5)], 0.95, 3.6, noise)
    assert gone == ([(1.62, 2.88, "1.5s pause")] if cut else [])


SO_TODAY = [("so", 2.0, 2.4), ("today", 2.45, 2.9)]


@pytest.mark.parametrize(
    "um,r0,reason",
    [
        ((1.0, 1.3), 0.5, "filler um"),
        ((0.97, 1.3), 1.0, "filler um"),  # starts 30 ms before the range: still in it
        ((0.5, 1.2), 1.0, "dead air before first word"),  # mostly before the range: not this range's filler
    ],
)
def test_dead_air_before_the_first_word_is_called_a_filler_when_an_um_lies_in_it(fake, um, r0, reason):
    assert _tight(fake, [("um", *um), *SO_TODAY], r0, 3.0) == ([(1.9, 3.0)], [(r0, 1.9, reason)])


def test_an_um_later_in_the_sentence_does_not_rename_the_dead_air_at_its_start(fake):
    words = [("so", 2.0, 2.4), ("um", 2.5, 2.8), ("today", 3.4, 3.9)]
    assert _tight(fake, words, 0.5, 4.5)[1] == [
        (0.5, 1.9, "dead air before first word"),
        (2.48, 3.28, "filler um"),
        (4.08, 4.5, "dead air after last word"),
    ]


def test_only_the_air_around_an_um_is_weighed_not_the_um_itself(fake, fresh):
    """The um is loud, of course. What decides is whether the rest of the stretch is quiet, and
    the rest starts 0.1 s clear of the um on each side."""
    assert _tight(fake, [("um", 1.2, 1.5), ("so", 1.6, 2.0), ("today", 2.05, 2.5)], 1.0, 2.6) == (
        [(1.5, 2.6)],
        [(1.0, 1.5, "filler um")],
    )
    assert _tight(fresh(), [("um", 1.2, 1.5), ("so", 1.8, 2.2), ("today", 2.25, 2.7)], 1.15, 2.8) == (
        [(1.7, 2.8)],
        [(1.15, 1.7, "filler um")],
    )


@pytest.mark.parametrize(
    "words,loud,r0,r1",
    [
        ([("um", 1.0, 1.3), *SO_TODAY], [(1.65, 1.9)], 0.9, 3.0),  # a laugh after the um
        ([("um", 1.0, 1.3), ("so", 1.5, 1.9), ("today", 1.95, 2.4)], [(0.55, 0.85)], 0.5, 2.5),  # a laugh before it
        (SO_TODAY, [(0.8, 1.6)], 0.5, 3.0),  # a laugh and no um
    ],
    ids=["laugh-after-um", "laugh-before-um", "laugh-alone"],
)
def test_a_reaction_before_the_first_word_is_kept_um_or_no_um(fake, words, loud, r0, r1):
    assert _tight(fake, words, r0, r1, loud=loud) == ([(r0, r1)], [])


def test_a_little_noise_beside_the_um_does_not_save_the_dead_air(fake):
    """A fifth of the air before the um is loud (a bump, a door): under the 30% that makes a reaction."""
    assert _tight(fake, [("um", 1.6, 1.9), *SO_TODAY], 1.0, 3.0, loud=[(1.0, 1.1)]) == (
        [(1.9, 3.0)],
        [(1.0, 1.9, "filler um")],
    )


@pytest.mark.parametrize(
    "hum,reason",
    [
        ((1.0, 1.4), "filler (heard 1.00–1.40s, no word)"),
        ((0.49, 0.9), "filler (heard 0.49–0.90s, no word)"),  # starts 10 ms before the range
    ],
)
def test_a_heard_filler_before_the_first_word_goes_with_the_dead_air(fake, hum, reason):
    assert _tight(fake, SO_TODAY, 0.5, 3.0, hums=[hum]) == ([(1.9, 3.0)], [(0.5, 1.9, reason)])


def test_a_heard_filler_after_the_last_word_goes_with_the_dead_air(fake):
    assert _tight(fake, SO_TODAY, 1.95, 4.5, hums=[(3.5, 3.9)]) == (
        [(1.95, 3.08)],
        [(3.08, 4.5, "filler (heard 3.50–3.90s, no word)")],
    )


SO__TODAY = [("so", 2.0, 2.3), ("today", 2.9, 3.4)]  # 0.6 s apart


def test_a_filler_is_named_only_in_the_stretch_it_is_in(fake):
    """A hum between the two words: the dead air before the first and after the last stay plain."""
    assert _tight(fake, [("so", 2.0, 2.3), ("go", 2.9, 3.1)], 0.5, 4.5, hums=[(2.55, 2.8)]) == (
        [(1.9, 2.42), (2.8, 3.28)],
        [
            (0.5, 1.9, "dead air before first word"),
            (2.42, 2.8, "filler (heard 2.55–2.80s, no word)"),
            (3.28, 4.5, "dead air after last word"),
        ],
    )


def test_an_um_that_fills_all_the_air_before_the_first_word_is_cut(fake):
    """Nothing is left over to weigh once the um and its 0.1 s margins are taken out."""
    assert _tight(fake, [("um", 1.2, 1.5), ("so", 1.6, 2.0), ("today", 2.05, 2.5)], 1.15, 2.6) == (
        [(1.5, 2.6)],
        [(1.15, 1.5, "filler um")],
    )


def test_the_margins_of_two_ums_close_together_are_not_counted_twice(fake):
    """ "um, um ... so": the margins around the two ums overlap. Only the air after them is weighed,
    and a fifth of it being loud is not a reaction."""

    def bump(_voice, total):
        total[160:168] = -16.0

    words = [("um", 1.0, 1.2), ("um", 1.25, 1.45), *SO_TODAY]
    assert _tight_with(fake, words, 0.9, 3.0, bump) == ([(1.9, 3.0)], [(0.9, 1.9, "filler um + um")])


@pytest.mark.parametrize(
    "hum,cut",
    [
        ((2.55, 2.8), (2.42, 2.8)),  # a breath after "so", then everything up to the end of the hum
        ((2.32, 2.88), (2.32, 2.88)),  # hum fills the gap: the breath never comes out of the hum
        ((2.55, 2.92), (2.42, 2.92)),  # hum laps 20 ms over "today": still this gap's filler
    ],
)
def test_a_heard_filler_between_words_is_cut_whole_with_a_breath_kept_where_there_is_one(fake, hum, cut):
    reason = f"filler (heard {hum[0]:.2f}–{hum[1]:.2f}s, no word)"
    assert _tight(fake, SO__TODAY, 1.95, 3.5, hums=[hum])[1] == [(*cut, reason)]


def test_the_breath_beside_a_heard_filler_is_measured_from_where_the_voice_stops(fake, fresh):
    """Quiet between word and hum on both sides: the cut starts 0.12 s after the voice of "so"
    ends (which is 0.1 s after its word time) and stops 0.12 s before the voice of "today" starts."""
    words = [("so", 2.0, 2.3), ("today", 3.3, 3.8)]
    assert _tight(fake, words, 1.95, 3.9, hums=[(2.7, 2.95)], speech_spans=[(2.0, 2.4), (3.2, 3.8)])[1] == [
        (2.52, 3.08, "filler (heard 2.70–2.95s, no word)")
    ]
    assert _tight(fresh(), [("so", 2.0, 2.3), ("today", 3.1, 3.6)], 1.95, 3.7, hums=[(2.6, 2.85)])[1] == [
        (2.42, 2.98, "filler (heard 2.60–2.85s, no word)")
    ]


def test_a_confident_um_touching_the_words_on_both_sides_is_cut_between_their_breaths(fake):
    """ "taipei" ends at 3.40, "um" is 3.40-3.80, "the" starts at 3.80: word times that touch."""
    words = [("taipei", 2.85, 3.4), ("um", 3.4, 3.8), ("the", 3.8, 4.2)]
    assert _tight(fake, words, 2.8, 4.3, speech_spans=[(2.85, 3.4), (3.8, 4.2)]) == (
        [(2.8, 3.52), (3.68, 4.3)],
        [(3.52, 3.68, "filler um")],
    )


def test_two_fillers_in_one_gap_are_one_cut_and_both_are_named(fake):
    words = [("so", 2.0, 2.3), ("um", 2.4, 2.6), ("uh", 2.7, 2.9), ("today", 3.0, 3.4)]
    assert _tight(fake, words, 1.95, 3.5, speech_spans=[(2.0, 2.3), (3.0, 3.4)])[1] == [(2.42, 2.88, "filler um + uh")]


def test_each_side_of_a_pause_is_cut_on_the_quietest_frame_within_50_ms_of_the_breath(fake):
    """Dips at 1.65 and 2.85 s are inside the two search windows (1.57-1.67 and 2.83-2.93) and win.
    Deeper dips just outside them (1.55, 2.2, 2.95 s) must not pull the cut."""

    def dips(voice, _total):
        for frame, level in ((154, -96.0), (164, -80.0), (219, -96.0), (284, -80.0), (294, -96.0)):
            voice[frame : frame + 3] = level

    assert _tight_with(fake, [("so", 1.0, 1.5), ("we", 3.0, 3.5)], 0.95, 3.6, dips) == (
        [(0.95, 1.65), (2.85, 3.6)],
        [(1.65, 2.85, "1.5s pause")],
    )


def test_a_cut_is_never_closer_than_40_ms_to_the_voice_however_little_breath_is_asked_for(fake, fresh):
    words = [("so", 1.0, 1.5), ("we", 3.0, 3.5)]
    assert _tight(fresh(Settings(pause_keep=0.02)), words, 0.95, 3.6)[1] == [(1.55, 2.94, "1.5s pause")]


def test_dead_air_after_the_last_word_is_cut_even_when_there_is_none_before_the_first(fake):
    assert _tight(fake, [("so", 1.0, 1.5)], 0.95, 3.0) == ([(0.95, 1.68)], [(1.68, 3.0, "dead air after last word")])


def test_a_quarter_of_a_second_of_air_or_less_at_either_end_is_left_alone(fake, fresh):
    assert _tight(fake, [("so", 1.0, 1.5)], 0.7, 1.7) == ([(0.7, 1.7)], [])
    assert _tight(fresh(), [("so", 1.0, 1.5)], 0.65, 1.7) == ([(0.65, 1.7)], [])  # exactly 0.25 s before the breath


def test_words_that_run_together_do_not_stop_a_later_pause_from_being_cut(fake):
    words = [("so", 1.0, 1.5), ("today", 1.5, 2.0), ("we", 3.5, 4.0)]
    assert _tight(fake, words, 0.95, 4.1)[1] == [(2.12, 3.38, "1.5s pause")]


def test_a_laugh_that_is_kept_does_not_stop_a_later_pause_from_being_cut(fake):
    words = [("that's", 1.0, 2.0), ("crazy", 2.0, 2.5), ("anyway", 4.5, 5.0), ("yes", 6.5, 7.0)]
    assert _tight(fake, words, 0.95, 7.1, loud=[(2.6, 4.3)])[1] == [(5.12, 6.38, "1.5s pause")]


def test_a_filler_too_tight_to_cut_does_not_stop_a_later_pause_from_being_cut(fake, fresh):
    words = [("walked", 1.0, 2.0), ("um", 2.05, 2.25), ("today", 2.3, 3.0), ("we", 4.5, 5.0)]
    spans = [(1.0, 2.0), (2.3, 3.0), (4.5, 5.0)]
    assert _tight(fake, words, 0.95, 5.1, speech_spans=spans)[1] == [(3.12, 4.38, "1.5s pause")]

    def dips(voice, _total):  # the same, where it is the quiet frames that end up too close
        voice[200:237] = -50.0
        voice[215:217] = voice[224:226] = -96.0

    words[1:3] = [("um", 2.05, 2.3), ("today", 2.37, 3.0)]
    spans[1] = (2.37, 3.0)
    assert _tight_with(fresh(), words, 0.95, 5.1, dips, speech_spans=spans)[1] == [(3.12, 4.38, "1.5s pause")]


def test_a_gap_with_under_120_ms_to_take_out_is_left_alone_however_quiet_its_edges(fake):
    """An "um" in a 0.3 s gap leaves 0.06 s between the two breaths. Quiet frames further out
    (at 2.08 and 2.22 s) are no reason to cut into the breaths to make room."""

    def dips(voice, _total):
        voice[200:230] = -50.0
        voice[207:210] = voice[221:224] = -96.0

    words = [("walked", 1.0, 2.0), ("um", 2.05, 2.25), ("today", 2.3, 3.0)]
    assert _tight_with(fake, words, 0.95, 3.1, dips, speech_spans=[(1.0, 2.0), (2.3, 3.0)]) == ([(0.95, 3.1)], [])


def test_a_single_short_word_between_two_pauses_is_kept_however_short_its_piece(fake):
    """ "so ... I ... go": the piece around "I" is 0.28 s, under min_piece, but it has a word in it."""
    assert _tight(fake, [("so", 1.0, 1.5), ("I", 3.0, 3.04), ("go", 4.5, 5.0)], 0.95, 5.1) == (
        [(0.95, 1.62), (2.88, 3.16), (4.38, 5.1)],
        [(1.62, 2.88, "1.5s pause"), (3.16, 4.38, "1.5s pause")],
    )
