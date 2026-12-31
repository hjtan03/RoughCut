"""What the FCPXML calls a clip's timecode agrees with how its start was counted."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from roughcut import fcpxml
from roughcut.timebase import timecode_to_frames

ITEM = {"clip": "C001", "in": 1.0, "out": 5.0, "tighten": False, "snap": False}


@pytest.mark.parametrize(
    "timecode, rate, declared",
    [
        ("10:00:00;00", "30000/1001", "DF"),
        ("10:00:00,00", "30000/1001", "DF"),  # was counted drop-frame and declared NDF
        ("10:00:00.00", "60000/1001", "DF"),
        ("10:00:00:00", "30000/1001", "NDF"),
        ("10:00:00;00", "30/1", "NDF"),  # was counted non-drop (nothing to drop at 30.000) and declared DF
    ],
)
def test_a_clip_is_declared_drop_frame_exactly_when_its_start_was_counted_that_way(
    fake, tmp_path, timecode, rate, declared
):
    r = Fraction(rate)
    src = fake.add("C001", 10.0, [], rate=rate, tc_frames=timecode_to_frames(timecode, r))
    src.info.timecode = timecode
    tl = fake.builder({"items": [ITEM], "timeline": {"fps": "29.97" if r.denominator == 1001 else "30"}}).build()
    root = ET.parse(fcpxml.write(tl, tmp_path / "t.fcpxml")).getroot()
    clip = root.find("./library/event/project/sequence/spine/asset-clip")
    asset = root.find("./resources/asset")
    assert clip is not None and asset is not None
    assert clip.get("tcFormat") == declared
    # The start is the frame count turned into seconds at the clip's real rate, either way.
    assert Fraction(asset.get("start").rstrip("s")) == Fraction(timecode_to_frames(timecode, r)) / r
    hour10 = 10 * 3600 * round(float(r))
    assert (timecode_to_frames(timecode, r) < hour10) is (declared == "DF")
