"""The notes of an edit as a marker EDL: the only way they reach a Resolve timeline."""

from __future__ import annotations

from fractions import Fraction

from roughcut.build import MarkerCue
from roughcut.deliver import marker_edl, write_marker_edl

ITEM = {"clip": "C001", "in": 1.0, "out": 9.0, "tighten": False, "snap": False}


def build(fake, rate="30", **plan):
    fake.add("C001", 20.0, [], rate="60000/1001" if rate == "59.94" else "30/1")
    return fake.builder({"items": [ITEM], "timeline": {"fps": rate}, **plan}).build()


def test_no_notes_no_file(fake, tmp_path):
    tl = build(fake)
    assert marker_edl(tl) is None
    assert write_marker_edl(tl, tmp_path / "x.edl") is None and not (tmp_path / "x.edl").exists()


def test_one_event_a_marker_in_the_layout_resolve_reads(fake, tmp_path):
    tl = build(fake, title="Day 1", markers=[{"at": {"tl": 2.0}, "note": "map here"}])
    tl.markers.append(MarkerCue(150, "REVIEW: possible filler", "review"))
    tl.markers.append(MarkerCue(90, "REPEAT: same footage as item 3", "warning"))
    path = write_marker_edl(tl, tmp_path / "Day_1_markers.edl")
    assert path is not None
    assert path.read_bytes().decode("utf-8") == (
        "TITLE: Day 1\r\n"
        "FCM: NON-DROP FRAME\r\n"
        "\r\n"
        "001 001 V C 00:00:02:00 00:00:02:01 00:00:02:00 00:00:02:01\r\n"
        "map here |C:ResolveColorBlue |M:note |D:1\r\n"
        "\r\n"
        "002 001 V C 00:00:03:00 00:00:03:01 00:00:03:00 00:00:03:01\r\n"
        "REPEAT: same footage as item 3 |C:ResolveColorYellow |M:check |D:1\r\n"
        "\r\n"
        "003 001 V C 00:00:05:00 00:00:05:01 00:00:05:00 00:00:05:01\r\n"
        "REVIEW: possible filler |C:ResolveColorRed |M:REVIEW |D:1\r\n"
        "\r\n"
    )


def test_timecodes_count_frames_of_the_timeline_from_zero_non_drop(fake):
    """On a 59.94 timeline the frame digits run to 59 and nothing is dropped: the FCPXML declares the
    timeline non-drop, and Resolve 21 starts it at 00:00:00:00."""
    tl = build(fake, rate="59.94")
    assert tl.rate == Fraction(60000, 1001)
    tl.markers += [MarkerCue(0, "first frame"), MarkerCue(59, "a"), MarkerCue(60, "b"), MarkerCue(60 * 61 + 1, "c")]
    text = marker_edl(tl)
    assert text is not None
    recs = [line.split()[6] for line in text.split("\r\n") if line[:3].isdigit()]
    assert recs[:3] == ["00:00:00:00", "00:00:00:59", "00:00:01:00"]
    assert ";" not in text


def test_notes_on_one_frame_are_one_marker_and_the_review_decides_its_colour(fake):
    tl = build(fake)
    tl.markers += [
        MarkerCue(30, "MAP", "note"),
        MarkerCue(30, "REVIEW: too loud?", "review"),
        MarkerCue(30, "MAP", "note"),
    ]
    text = marker_edl(tl)
    assert text is not None and text.count(" 001 V C ") == 1
    assert "MAP · REVIEW: too loud? |C:ResolveColorRed |M:REVIEW |D:1" in text


def test_a_note_cannot_break_the_marker_line(fake):
    tl = build(fake, title="A | B")
    tl.markers.append(MarkerCue(30, "left|right\nsecond line   “quoted” ¥980 豚骨", "note"))
    text = marker_edl(tl)
    assert text is not None
    assert "TITLE: A / B\r\n" in text
    assert "left/right second line “quoted” ¥980 豚骨 |C:ResolveColorBlue |M:note |D:1\r\n" in text
    assert all(line.count("|") in (0, 3) for line in text.split("\r\n"))


def test_a_note_at_the_very_end_is_put_on_the_last_frame(fake):
    tl = build(fake)
    tl.markers.append(MarkerCue(tl.total_frames + 5, "after the end"))
    text = marker_edl(tl)
    assert text is not None
    last = tl.total_frames - 1
    assert f"00:00:{last // 30:02d}:{last % 30:02d} " in text
