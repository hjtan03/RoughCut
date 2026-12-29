"""`roughcut where`: times read off Resolve (hour offset, frame-counting timecode) and playheads
parked exactly on a cut."""

from __future__ import annotations

import json
import random
from fractions import Fraction
from types import SimpleNamespace

import pytest

from roughcut.pipeline import edit_frame, where
from roughcut.timebase import frames_to_timecode

NTSC = Fraction(30000, 1001)


def test_non_drop_resolve_timecode_counts_frames_not_seconds():
    # 29.97 timeline, NDF (what the FCPXML declares): 01:00:10:00 is frame 300 = 10.01 s, not 13.6 s.
    assert edit_frame("01:00:10:00", NTSC, 3000) == (300, " (read as an hour-offset Resolve timecode)")
    assert edit_frame("01:00:10;00", NTSC, 3000)[0] == 300  # drop-frame display
    assert edit_frame("01:01:40:00", Fraction(60000, 1001), 9000)[0] == 6000


def test_hour_offset_without_frames():
    # "01:03:12 too long": 3 min 12 s of timecode = 192 * 30 frames.
    assert edit_frame("01:03:12", NTSC, 9000)[0] == 5760
    assert edit_frame("01:03:12", Fraction(25), 9000)[0] == 4800


def test_player_times_are_real_seconds():
    assert edit_frame("3:12", NTSC, 9000) == (5754, "")
    assert edit_frame("10.0", Fraction(25), 9000) == (250, "")
    assert edit_frame("00:00:10:00", NTSC, 3000) == (300, "")  # report.md timecodes start at zero


def _project(tmp_path, rate: Fraction, durs: list[int]):
    out = tmp_path / "out" / "v1"
    out.mkdir(parents=True)
    (tmp_path / "out" / "LATEST").write_text("v1\n")
    els, at = [], 0
    for k, d in enumerate(durs, start=1):
        els.append(
            {
                "item": k,
                "at": round(at / float(rate), 3),
                "dur": round(d / float(rate), 3),
                "clip": f"C{k:03d}",
                "src_in": 1.0,
                "src_out": 1.0 + d / float(rate),
                "scale": 1.0,
                "words": "",
            }
        )
        at += d
    (out / "timeline.json").write_text(
        json.dumps({"duration": round(at / float(rate), 3), "fps": str(rate), "elements": els, "labels": []})
    )
    return SimpleNamespace(out_dir=tmp_path / "out", name="t")


@pytest.mark.parametrize("rate", [NTSC, Fraction(60000, 1001), Fraction(24000, 1001), Fraction(25)])
def test_playhead_on_a_cut_finds_the_shot_that_starts_there(tmp_path, rate):
    rng = random.Random(7)
    durs = [rng.randint(8, 400) for _ in range(300)]
    proj = _project(tmp_path, rate, durs)
    at = 0
    for k, d in enumerate(durs, start=1):
        for frame in (at, at + d - 1):
            tc = frames_to_timecode(frame, rate)
            assert f"item {k}:" in where(proj, tc), (k, frame, tc)
        at += d
    with pytest.raises(ValueError, match="past the end"):  # an error (exit code 1), not an answer
        where(proj, frames_to_timecode(at, rate))


def test_resolve_timecode_on_a_cut(tmp_path):
    proj = _project(tmp_path, NTSC, [300, 300, 300])
    assert "item 2:" in where(proj, "01:00:10:00")  # first frame of the second shot
    assert "item 1:" in where(proj, "01:00:09:29")
