from fractions import Fraction

import pytest

from roughcut import timebase as tb


@pytest.mark.parametrize(
    "measured,expected",
    [
        (29.97002997, Fraction(30000, 1001)),
        (29.98, Fraction(30000, 1001)),
        (30.0, Fraction(30)),
        (59.94, Fraction(60000, 1001)),
        (23.976, Fraction(24000, 1001)),
        (25.0, Fraction(25)),
        (119.88, Fraction(120000, 1001)),
    ],
)
def test_snap_rate(measured, expected):
    assert tb.snap_rate(measured) == expected


def test_snap_rate_leaves_odd_rates_alone():
    assert abs(float(tb.snap_rate(14.5)) - 14.5) < 1e-6


@pytest.mark.parametrize(
    "text,value",
    [
        ("30000/1001", Fraction(30000, 1001)),
        ("25/1", Fraction(25)),
        ("29.97", Fraction(2997, 100)),
        ("0/0", None),
        ("", None),
        ("x", None),
    ],
)
def test_parse_rate(text, value):
    assert tb.parse_rate(text) == value


def test_drop_frame_hour_is_107892_frames():
    r = Fraction(30000, 1001)
    assert tb.timecode_to_frames("01:00:00;00", r) == 107892
    assert tb.timecode_to_frames("01:00:00:00", r) == 108000  # NDF counting


@pytest.mark.parametrize("frames", [0, 1, 1799, 1800, 1801, 17982, 107891, 107892, 123456])
def test_drop_frame_roundtrip(frames):
    r = Fraction(30000, 1001)
    tc = tb.frames_to_timecode(frames, r, drop_frame=True)
    assert tb.timecode_to_frames(tc, r) == frames


def test_drop_frame_skips_frame_numbers():
    r = Fraction(30000, 1001)
    assert tb.frames_to_timecode(1800, r, drop_frame=True) == "00:01:00;02"


def test_fcp_time():
    assert tb.fcp_time(Fraction(0)) == "0s"
    assert tb.fcp_time(Fraction(5)) == "5s"
    assert tb.fcp_time(Fraction(1001, 30000)) == "1001/30000s"


@pytest.mark.parametrize("text,sec", [("83.5", 83.5), ("1:23.5", 83.5), ("01:02:03", 3723.0)])
def test_parse_time(text, sec):
    assert tb.parse_time(text) == pytest.approx(sec)


def test_parse_time_timecode_needs_rate():
    assert tb.parse_time("00:00:01:15", Fraction(30)) == pytest.approx(1.5)
    with pytest.raises(ValueError):
        tb.parse_time("00:00:01:15")


@pytest.mark.parametrize(
    "seconds,expected",
    [
        (59.96, "1:00.0"),
        (119.99, "2:00.0"),
        (3599.97, "1:00:00.0"),
        (59.94, "0:59.9"),
        (0.04, "0:00.0"),
        (32.4, "0:32.4"),
    ],
)
def test_a_time_just_under_a_minute_never_reads_as_sixty_seconds(seconds, expected):
    """The seconds were rounded after the minutes were split off: 59.96 printed as "0:60.0"."""
    from roughcut.timebase import fmt_seconds

    assert fmt_seconds(seconds) == expected


@pytest.mark.parametrize(
    "tc, rate, drop",
    [
        ("19:06:06;16", "60000/1001", True),  # the DJI clip Resolve 21 showed with this Start TC, frame-exact
        ("01:00:00;00", "30000/1001", True),
        ("01:00:00,00", "30000/1001", True),  # the same thing, spelt the way some cameras and tools spell it
        ("01:00:00.00", "60000/1001", True),
        ("01:00:00:00", "30000/1001", False),
        ("01:00:00;00", "30/1", False),  # nothing is dropped at a whole rate, whatever the separator
        ("01:00:00;00", "24000/1001", False),  # 23.976 has no drop-frame
        ("01:00:00;00", "25/1", False),
    ],
)
def test_one_rule_says_whether_a_timecode_is_drop_frame(tc, rate, drop):
    rate = Fraction(rate)
    assert tb.is_drop_timecode(tc, rate) is drop
    plain = tb.timecode_to_frames(tc.replace(";", ":").replace(",", ":").replace(".", ":"), rate)
    assert (tb.timecode_to_frames(tc, rate) != plain) is drop  # the count and the label can never disagree
