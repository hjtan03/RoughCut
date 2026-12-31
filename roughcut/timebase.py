"""Exact frame/time math.

Everything that ends up in a timeline is expressed in whole frames of a
rational frame rate (e.g. 30000/1001). Floats are only used for analysis
(where a few milliseconds don't matter) and are converted to frames exactly
once, here.
"""

from __future__ import annotations

import re
from fractions import Fraction

# Broadcast/camera rates a phone or camera actually records at. Variable-frame-rate
# phone footage reports averages like 29.98 or 59.93; snapping those to the
# nominal rate avoids odd frameDurations that NLEs reject or mis-conform.
STANDARD_RATES: tuple[Fraction, ...] = (
    Fraction(24000, 1001),
    Fraction(24),
    Fraction(25),
    Fraction(30000, 1001),
    Fraction(30),
    Fraction(48),
    Fraction(50),
    Fraction(60000, 1001),
    Fraction(60),
    Fraction(100),
    Fraction(120000, 1001),
    Fraction(120),
    Fraction(240),
)


def parse_rate(text: str | None) -> Fraction | None:
    """Parse an ffprobe rate string ('30000/1001', '29.97', '0/0')."""
    if not text:
        return None
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            if float(den) == 0:
                return None
            value = (
                Fraction(int(num), int(den)) if num.isdigit() and den.isdigit() else Fraction(float(num) / float(den))
            )
        else:
            value = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None
    return value if value > 0 else None


def snap_rate(rate: Fraction | float, tolerance: float = 0.006) -> Fraction:
    """Snap a measured rate to the nearest standard rate within `tolerance` (relative)."""
    rate = Fraction(rate)
    best = min(STANDARD_RATES, key=lambda r: abs(float(r) - float(rate)))
    if abs(float(best) - float(rate)) / float(best) <= tolerance:
        return best
    return rate.limit_denominator(1001)


def is_drop_frame_rate(rate: Fraction) -> bool:
    return rate.denominator == 1001


def nominal_fps(rate: Fraction) -> int:
    """Timecode base: 30 for 29.97, 24 for 23.976, 60 for 59.94."""
    return round(float(rate))


def seconds_to_frames(seconds: float | Fraction, rate: Fraction) -> int:
    return int(round(Fraction(seconds) * rate)) if isinstance(seconds, Fraction) else int(round(seconds * float(rate)))


def frames_to_seconds(frames: int, rate: Fraction) -> Fraction:
    return Fraction(frames) / rate


def fcp_time(seconds: Fraction) -> str:
    """FCPXML rational time string: '0s', '5s', '1001/30000s'."""
    seconds = Fraction(seconds)
    if seconds.denominator == 1:
        return f"{seconds.numerator}s"
    return f"{seconds.numerator}/{seconds.denominator}s"


_TC_RE = re.compile(r"^(\d{1,2})[:;.](\d{2})[:;.](\d{2})([:;.,])(\d{2,3})$")


def is_drop_timecode(tc: str, rate: Fraction) -> bool:
    """Is this timecode counted drop-frame at this rate? ';' before the frames means drop-frame, and
    so do ',' and '.', which some cameras and tools write instead. Only 29.97 and 59.94 have
    drop-frame: on any other rate the separator is a spelling and nothing is dropped.

    One answer for the frame count and for what the FCPXML calls the clip. They used to disagree: a
    clip written `01:00:00,00` was counted drop-frame and declared non-drop."""
    m = _TC_RE.match(tc.strip())
    return m is not None and m[4] in (";", ",", ".") and is_drop_frame_rate(rate) and nominal_fps(rate) in (30, 60)


def timecode_to_frames(tc: str, rate: Fraction) -> int:
    """Convert SMPTE timecode to a frame count (drop-frame when `is_drop_timecode` says so)."""
    m = _TC_RE.match(tc.strip())
    if not m:
        raise ValueError(f"not a timecode: {tc!r}")
    hh, mm, ss, ff = int(m[1]), int(m[2]), int(m[3]), int(m[5])
    base = nominal_fps(rate)
    total = ((hh * 60 + mm) * 60 + ss) * base + ff
    if is_drop_timecode(tc, rate):
        drop = 2 if base == 30 else 4
        total_minutes = hh * 60 + mm
        total -= drop * (total_minutes - total_minutes // 10)
    return total


def frames_to_timecode(frames: int, rate: Fraction, drop_frame: bool = False) -> str:
    base = nominal_fps(rate)
    if drop_frame and is_drop_frame_rate(rate) and base in (30, 60):
        drop = 2 if base == 30 else 4
        per_10min = base * 600 - drop * 9
        per_min = base * 60 - drop
        d, m = divmod(frames, per_10min)
        if m > drop:
            frames += drop * 9 * d + drop * ((m - drop) // per_min)
        else:
            frames += drop * 9 * d
        sep = ";"
    else:
        sep = ":"
    ff = frames % base
    s = frames // base
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}{sep}{ff:02d}"


def parse_time(text: str, rate: Fraction | None = None) -> float:
    """Parse user-facing times: '83.5', '1:23.5', '01:02:03', '00:01:23:12' (needs rate)."""
    text = text.strip()
    if _TC_RE.match(text) and text.count(":") + text.count(";") == 3:
        if rate is None:
            raise ValueError("a frame-based timecode needs a frame rate")
        return float(frames_to_seconds(timecode_to_frames(text, rate), rate))
    parts = text.split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"cannot parse time {text!r}")
    value = 0.0
    for p in parts:
        value = value * 60 + float(p)
    return value


def fmt_seconds(seconds: float) -> str:
    """Human time m:ss.s (or h:mm:ss.s)."""
    # Round first: splitting off the minutes and then rounding the rest printed 59.96 as "0:60.0".
    seconds = round(max(0.0, float(seconds)), 1)
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    if h:
        return f"{h}:{m:02d}:{s:04.1f}"
    return f"{m}:{s:04.1f}"
