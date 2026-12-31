"""Warnings for what Resolve drops or may misread (docs/resolve-compatibility.md)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from roughcut import evaluate, resolve
from roughcut.build import MusicCue
from roughcut.report import write_report

from .conftest import media_info, words_from

ITEM = {"clip": "C001", "in": 1.0, "out": 5.0, "tighten": False, "snap": False}


def build(fake, **plan):
    return fake.builder({"items": [ITEM], **plan}).build()


def test_a_plain_edit_has_nothing_to_warn_about(fake):
    fake.add("C001", 10.0, [])
    assert resolve.warnings(build(fake)) == []


def test_notes_are_not_in_the_timeline_file_and_the_note_says_where_they_are(fake):
    fake.add("C001", 10.0, [])
    one = build(fake, markers=[{"at": {"item": 1}, "note": "look"}])
    assert "this note is in the markers .edl written beside it" in resolve.warnings(one)[0]
    two = build(fake, markers=[{"at": {"item": 1}, "note": "a"}, {"at": {"item": 1, "offset": 1}, "note": "b"}])
    assert "these 2 notes are in the markers .edl" in resolve.warnings(two)[0]
    assert all(resolve.is_standing(w) for w in resolve.warnings(two))


@pytest.mark.parametrize(
    "clip, timeline, warned",
    [
        ("30000/1001", "30", True),
        ("60000/1001", "30", True),
        ("24000/1001", "24", True),
        ("30/1", "29.97", False),  # a whole-rate clip on a 1001-type timeline: its rounded rate is its own
        ("30/1", "59.94", False),  # seen in Resolve 21: frames 300 and 15000 of a 30 fps clip, exact
        ("60/1", "59.94", False),
        ("60000/1001", "29.97", False),  # one family: exact
        ("50/1", "25", False),
        ("25/1", "29.97", False),  # not two spellings of one rate
    ],
)
def test_clips_counted_at_the_other_rate(fake, clip, timeline, warned):
    fake.add("C001", 400.0, [], rate=clip)
    tl = fake.builder({"items": [{**ITEM, "in": 300.0, "out": 304.0}], "timeline": {"fps": timeline}}).build()
    found = [w for w in resolve.warnings(tl) if "C001: shot at" in w]
    assert bool(found) is warned
    if clip == "30000/1001":
        assert "up to 9 frame(s) off" in found[0] and '"fps": "29.97"' in found[0]


def test_an_early_cut_without_timecode_is_not_worth_a_warning(fake):
    fake.add("C001", 400.0, [], rate="30000/1001")
    assert resolve.warnings(build(fake, timeline={"fps": "30"})) == []  # 0.03 frames


def test_time_of_day_timecode_makes_it_large(fake):
    fake.add("C001", 10.0, [], rate="30000/1001", tc_frames=14 * 3600 * 30)
    assert "up to 50 s off" in resolve.warnings(build(fake, timeline={"fps": "30"}))[0]


def test_two_files_with_one_name(fake):
    a, b = fake.add("C001", 10.0, []), fake.add("C002", 10.0, [])
    a.path, b.path = "/day1/clip.MP4", "/day2/clip.mp4"
    tl = fake.builder({"items": [ITEM, {**ITEM, "clip": "C002"}]}).build()
    assert "same name (clip.MP4)" in resolve.warnings(tl)[0].replace("clip.mp4", "clip.MP4")
    twice = fake.builder({"items": [ITEM, {**ITEM, "in": 6.0, "out": 8.0}]}).build()
    assert resolve.warnings(twice) == []


def test_a_recorder_wav_as_music(fake, tmp_path):
    fake.add("C001", 10.0, [])
    tl = build(fake)
    wav = tmp_path / "zoom.wav"
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1:r=48000"]
    if subprocess.run(["which", "ffmpeg"], capture_output=True).returncode:
        pytest.skip("needs ffmpeg")
    for extra, warned in ((["-write_bext", "1", "-metadata", f"time_reference={48000 * 7200}"], True), ([], False)):
        subprocess.run([*cmd, *extra, "-y", str(wav)], check=True)
        tl.music = [MusicCue(1, wav, media_info(), 0, 30, 0.0, -18.0)]
        found = [w for w in resolve.warnings(tl) if "zoom.wav" in w]
        assert bool(found) is warned
        if warned:
            assert "(2.0 h)" in found[0]


def test_the_report_says_where_notes_and_captions_really_go(fake, tmp_path):
    fake.add("C001", 10.0, words_from([(2.0, 2.4, "hello"), (2.5, 2.9, "there")]))
    tl = build(fake, captions="spoken", markers=[{"at": {"item": 1}, "note": "look"}])
    out = {"fcpxml": Path("t.fcpxml"), "srt": Path("t.srt")}
    write_report(fake.project, tl, tmp_path / "r.md", out, {}, {}, {}, [], [])
    text = (tmp_path / "r.md").read_text()
    assert "Using Timecode" in text and "listed under **Markers**" in text and "Markers index" not in text
    assert "starts at **00:00:01:00**" in text  # said 1.0 s into the item


@pytest.mark.parametrize("folder", [True, False])
def test_an_export_without_markers_is_explained(fake, tmp_path, folder):
    text = '<fcpxml version="1.9"><resources/><library><event><project><sequence><spine/></sequence></project></event></library></fcpxml>'
    target = tmp_path / "labels.fcpxmld" if folder else tmp_path / "labels.fcpxml"
    if folder:
        target.mkdir()
        with pytest.raises(evaluate.LabelsError, match="without an Info.fcpxml"):
            evaluate.run(fake.project, target)
    (target / "Info.fcpxml" if folder else target).write_text(text)
    with pytest.raises(evaluate.LabelsError, match="no markers in it at all"):
        evaluate.run(fake.project, target)
    assert evaluate.store_dir(fake.project, tmp_path / "a.fcpxmld" / "Info.fcpxml").name == "a"
