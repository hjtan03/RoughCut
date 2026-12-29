"""Property tests: frame arithmetic that must hold for every rate and every frame, and timeline
invariants that must hold for every plan."""

from __future__ import annotations

import tempfile
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, event, example, given, settings
from hypothesis import strategies as st

from roughcut import fcpxml, timebase
from roughcut.build import Black, BuildError, Piece
from roughcut.timebase import (
    STANDARD_RATES,
    fcp_time,
    frames_to_seconds,
    frames_to_timecode,
    parse_time,
    seconds_to_frames,
    snap_rate,
    timecode_to_frames,
)

from .conftest import FakeProject, words_from

rates = st.sampled_from(STANDARD_RATES)
DROP = [r for r in STANDARD_RATES if r.denominator == 1001 and round(float(r)) in (30, 60)]
DAY = 24 * 3600


def day_of_frames(rate: Fraction) -> int:
    return timebase.nominal_fps(rate) * DAY


frame_at = st.builds(lambda r, x: (r, int(x * (day_of_frames(r) - 1))), rates, st.floats(0, 1))


# ------------------------------------------------------------------------------- frames <-> time


@given(frame_at)
def test_frame_to_seconds_and_back_is_exact_at_every_rate(rf):
    rate, n = rf
    exact = frames_to_seconds(n, rate)
    assert seconds_to_frames(exact, rate) == n
    assert seconds_to_frames(float(exact), rate) == n  # also through a float (plan.json, JSON)
    assert seconds_to_frames(round(float(exact), 3), rate) == n or float(rate) > 480  # and rounded to a millisecond


@given(frame_at, st.floats(-0.49, 0.49))
def test_a_time_inside_a_frame_belongs_to_the_nearest_frame(rf, part):
    rate, n = rf
    assert seconds_to_frames(float(frames_to_seconds(n, rate)) + part / float(rate), rate) == n


@given(rates, st.floats(0, 36000), st.floats(0, 36000))
def test_frames_never_go_backwards(rate, a, b):
    a, b = sorted((a, b))
    assert seconds_to_frames(a, rate) <= seconds_to_frames(b, rate)


@given(frame_at)
def test_fcpxml_times_are_exact_fractions_on_the_frame_grid(rf):
    rate, n = rf
    text = fcp_time(frames_to_seconds(n, rate))
    assert text.endswith("s")
    back = Fraction(text[:-1])
    assert back == Fraction(n) / rate and (back * rate).denominator == 1
    assert back.denominator <= rate.numerator  # 1001/30000s, never a float dump


@given(rates, st.floats(-0.004, 0.004))
def test_a_measured_rate_snaps_to_its_standard_rate(rate, drift):
    # 30 and 29.97 are 0.1% apart: within 0.04% of a standard rate there is no doubt which one it is.
    assert snap_rate(float(rate) * (1 + drift * 0.1)) == rate
    assert snap_rate(rate) == rate


# ------------------------------------------------------------------------------- timecode


@given(frame_at)
def test_non_drop_timecode_round_trips(rf):
    rate, n = rf
    tc = frames_to_timecode(n, rate)
    assert ";" not in tc and timecode_to_frames(tc, rate) == n


@given(st.sampled_from(DROP), st.floats(0, 1))
def test_drop_frame_timecode_round_trips_and_never_shows_a_dropped_number(rate, x):
    n = int(x * (float(rate) * DAY - 1))
    tc = frames_to_timecode(n, rate, drop_frame=True)
    assert ";" in tc
    assert timecode_to_frames(tc, rate) == n
    hh, mm, rest = tc.split(":")
    ss, ff = rest.split(";")
    dropped = 2 if round(float(rate)) == 30 else 4
    if int(ss) == 0 and int(mm) % 10 != 0:
        assert int(ff) >= dropped, tc
    assert int(mm) < 60 and int(ss) < 60 and int(ff) < round(float(rate))


@given(st.sampled_from(DROP), st.floats(0, 1))
def test_drop_frame_timecode_keeps_wall_clock_time(rate, x):
    """What drop-frame is for: the timecode reads as real elapsed time, all day. (It is allowed
    two dropped numbers' worth of wobble inside each ten minutes, and gains 86 ms a day.)"""
    n = int(x * (float(rate) * DAY - 1))
    tc = frames_to_timecode(n, rate, drop_frame=True)
    hh, mm, rest = tc.split(":")
    ss, ff = rest.split(";")
    shown = int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ff) / round(float(rate))
    assert abs(shown - n / float(rate)) < 0.2
    plain = timecode_to_frames(frames_to_timecode(n, rate), rate) / round(float(rate))
    assert n < 2000 or abs(plain - n / float(rate)) > abs(shown - n / float(rate)) or n / float(rate) < 120


@given(st.sampled_from(DROP), st.integers(0, 30 * DAY))
def test_drop_frame_timecode_counts_up_one_frame_at_a_time(rate, n):
    n = min(n, int(float(rate) * DAY) - 2)
    a = timecode_to_frames(frames_to_timecode(n, rate, True), rate)
    b = timecode_to_frames(frames_to_timecode(n + 1, rate, True), rate)
    assert b == a + 1
    assert frames_to_timecode(n, rate, True) < frames_to_timecode(n + 1, rate, True)


@given(st.sampled_from([r for r in STANDARD_RATES if r not in DROP]), st.integers(0, 10**6))
def test_drop_frame_is_only_used_where_it_exists(rate, n):
    assert frames_to_timecode(n, rate, drop_frame=True) == frames_to_timecode(n, rate)  # 23.976, 25, 30 …


@given(frame_at)
def test_a_timecode_typed_by_the_user_lands_on_its_frame(rf):
    rate, n = rf
    assume(timebase.nominal_fps(rate) <= 100)  # hh:mm:ss:ff has two frame digits
    seconds = parse_time(frames_to_timecode(n, rate), rate)
    assert seconds_to_frames(seconds, rate) == n


# ------------------------------------------------------------------------------- build quantisation

_FOLDER = tempfile.TemporaryDirectory(prefix="roughcut-prop-")  # removed when the tests end
TMP = Path(_FOLDER.name)
CLIP_RATES = [
    Fraction(24000, 1001),
    Fraction(24),
    Fraction(25),
    Fraction(30000, 1001),
    Fraction(30),
    Fraction(50),
    Fraction(60000, 1001),
    Fraction(60),
    Fraction(120),
]


@st.composite
def clips(draw):
    """A source file: rate, length, talking with pauses of every size, camera cuts."""
    rate = draw(st.sampled_from(CLIP_RATES))
    duration = draw(st.floats(0.4, 40.0))
    words, t = [], draw(st.floats(0.0, 3.0))
    while t < duration - 0.3 and len(words) < 40:
        length = draw(st.floats(0.08, 0.9))
        if t + length > duration:
            break
        words.append(
            (round(t, 3), round(t + length, 3), draw(st.sampled_from(["so", "um", "today", "we", "uh", "walked"])))
        )
        t += length + draw(st.sampled_from([0.02, 0.05, 0.2, 0.44, 0.46, 0.8, 1.5, 4.0]))
    cuts = sorted(set(draw(st.lists(st.floats(0.2, max(0.21, duration - 0.2)).map(lambda v: round(v, 3)), max_size=3))))
    return rate, duration, words, [c for c in cuts if 0.1 < c < duration - 0.1]


@st.composite
def plans(draw):
    sources = draw(st.lists(clips(), min_size=1, max_size=3))
    items = []
    for _ in range(draw(st.integers(1, 6))):
        if draw(st.integers(0, 14)) == 0:
            items.append({"black": draw(st.floats(0.05, 3.0))})
            continue
        k = draw(st.integers(0, len(sources) - 1))
        duration = sources[k][1]
        a = round(draw(st.floats(0.0, duration)), 3)
        b = round(a + draw(st.one_of(st.floats(0.002, 0.2), st.floats(0.2, duration + 2.0))), 3)  # may run past the end
        item = {"clip": f"C{k + 1:03d}", "in": a, "out": b}
        tighten = draw(st.sampled_from([None, True, False]))
        if tighten is not None:
            item["tighten"] = tighten
        if draw(st.booleans()):
            item["allow_repeat"] = True
        items.append(item)
    fps = draw(st.sampled_from([None, "23.976", "24", "25", "29.97", "30", "50", "59.94", "60"]))
    return sources, items, fps


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(plans())
@example(([(Fraction(24000, 1001), 1.0, [], [0.594, 0.625])], [{"clip": "C001", "in": 0.0, "out": 1.0}], None))
@example(([(Fraction(120), 2.0, [(0.844, 1.719, "so")], [1.0])], [{"clip": "C001", "in": 0.75, "out": 1.75}], "23.976"))
def test_every_timeline_is_gapless_non_overlapping_and_inside_its_media(case):
    sources, items, fps = case
    fake = FakeProject(TMP)
    for k, (rate, duration, words, cuts) in enumerate(sources):
        fake.add(f"C{k + 1:03d}", duration, words_from(words), cuts=cuts, rate=f"{rate.numerator}/{rate.denominator}")
    plan = {"items": items}
    if fps:
        plan["timeline"] = {"fps": fps}
    try:
        tl = fake.builder(plan).build()
    except BuildError as e:
        # A plan can be refused (an item with nothing in it), but only with a reason per problem.
        assert e.errors and all(isinstance(x, str) and x for x in e.errors)
        event("refused: " + e.errors[0].split(":")[-1].strip()[:40])
        return
    event(f"built, {min(len(tl.pieces), 8)}{'+' if len(tl.pieces) > 8 else ''} pieces")

    pos = 0
    for el in tl.elements:
        assert el.tl_start == pos, "a gap or an overlap on the timeline"
        assert el.tl_dur >= 1
        pos += el.tl_dur
        if isinstance(el, Black):
            assert el.tl_dur == max(1, seconds_to_frames(el.seconds, tl.rate))  # planned gaps keep their length
            continue
        assert isinstance(el, Piece)
        r = el.src.info.fps
        frames_in_file = int(el.src.info.duration * float(r) + 1e-6)
        assert 0 <= el.src_in_f < frames_in_file
        used = Fraction(el.tl_dur) / tl.rate * r  # source frames this piece plays
        assert el.src_in_f + used <= frames_in_file, "plays past the end of the file"
        assert el.src_in == pytest.approx(float(Fraction(el.src_in_f) / r), abs=1e-9)
        assert 0 <= el.src_in and el.src_out <= el.src.info.duration + 1e-6
    assert tl.total_frames == pos

    # Timeline frame k of a piece shows the source frame at src_in + k / timeline rate. (On a timeline
    # slower than the clip, a 120 fps clip at 24 say, one timeline frame spans several source frames.)
    def last_shown(p: Piece) -> int:
        return p.src_in_f + int(Fraction(p.tl_dur - 1) / tl.rate * p.src.info.fps)

    # Inside one plan item, pieces go forward through the file and never show a frame twice.
    by_item: dict[int, list[Piece]] = {}
    for p in tl.pieces:
        by_item.setdefault(p.item, []).append(p)
    for same in by_item.values():
        for a, b in zip(same, same[1:]):
            assert b.src_in_f > last_shown(a), "a source frame is shown twice"

    # A piece never shows a frame from the far side of a camera cut.
    for p in tl.pieces:
        for c in fake.analyses[p.clip].cut_times:
            cf = seconds_to_frames(c, p.src.info.fps)
            assert not (p.src_in_f < cf <= last_shown(p)), (
                f"piece {p.src_in_f}–{last_shown(p)} crosses the cut at frame {cf}"
            )

    # And the file Resolve reads says the same thing.
    out = fcpxml.write(tl, TMP / "t.fcpxml")
    fcpxml.verify(out, tl)
