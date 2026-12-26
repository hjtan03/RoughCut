"""Corners of the frame math that the rest of the suite walks past: timecodes that are not
timecodes, clips with no sound to measure, reactions at the very start of a range, and anchors,
labels, captions and music at the last frame of the timeline."""
from __future__ import annotations

import shutil
import wave
from fractions import Fraction

import numpy as np
import pytest

from roughcut import timebase as tb
from roughcut.audio import AudioFeatures
from roughcut.build import Black, BuildError, FillerCheck, build_timeline, chunk_captions
from roughcut.plan import Plan

from .conftest import words_from

NTSC = Fraction(30000, 1001)


def plan(*items, **extra):
    return {"schema": "roughcut.plan/1", "items": list(items), **extra}


def no_sound(duration: float) -> AudioFeatures:
    """What a clip with no audio track has: features of zero length."""
    return AudioFeatures(voice_db=np.zeros(0, np.float32), total_db=np.zeros(0, np.float32),
                         vad=np.zeros(0, bool), duration=duration)


def removed(tl) -> list[tuple[float, float, str]]:
    return [(round(r.start, 3), round(r.end, 3), r.reason) for r in tl.removed]


# ------------------------------------------------------------------------------- timebase

def test_frame_duration_is_the_exact_reciprocal_of_the_rate():
    assert tb.frame_duration(NTSC) == Fraction(1001, 30000)
    assert tb.frame_duration(Fraction(25)) == Fraction(1, 25)


@pytest.mark.parametrize("text", ["", "1:23.5", "01:02:03", "aa:bb:cc:dd", "00:00:00:0", "00:00:00:0000", "000:00:00:00"])
def test_text_that_is_not_a_timecode_is_refused_by_name(text):
    with pytest.raises(ValueError) as e:
        tb.timecode_to_frames(text, NTSC)
    assert str(e.value) == f"not a timecode: {text!r}"


def test_timecode_may_have_spaces_around_it_and_a_one_digit_hour():
    assert tb.timecode_to_frames("  1:00:00:00 ", Fraction(25)) == 90000
    assert tb.timecode_to_frames("00:00:01:12\n", Fraction(24)) == 36


def test_time_with_too_many_parts_is_refused():
    with pytest.raises(ValueError) as e:
        tb.parse_time("1:2:3:4:5")
    assert str(e.value) == "cannot parse time '1:2:3:4:5'"
    with pytest.raises(ValueError):
        tb.parse_time("1:2:3:4")               # four parts, but not hh:mm:ss:ff


def test_parse_time_reads_drop_frame_timecode_as_real_seconds():
    # 00:01:00;02 is frame 1800 at 29.97: 60.06 s of real time, not 60.067.
    assert tb.parse_time("00:01:00;02", NTSC) == pytest.approx(1800 * 1001 / 30000, abs=1e-12)
    assert tb.parse_time(" 1:23.5 ") == 83.5


@pytest.mark.parametrize("seconds,text", [(0, "0:00.0"), (5.04, "0:05.0"), (83.5, "1:23.5"), (600, "10:00.0"),
                                          (3600, "1:00:00.0"), (3661.5, "1:01:01.5"), (36000 + 59, "10:00:59.0"),
                                          (-3.0, "0:00.0")])
def test_human_times_are_minutes_and_seconds_with_hours_only_when_needed(seconds, text):
    assert tb.fmt_seconds(seconds) == text


# ------------------------------------------------------------------------------- tightening

def test_reaction_at_the_very_start_keeps_the_range_from_its_in_point(fake):
    """A laugh 0.1 s into the range: there is no dead air before it worth a cut, so the piece
    starts exactly where the plan said, and only the dead air after the laugh goes."""
    fake.add("C001", 12.0, [], loud=[(0.6, 1.6)])
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 6.0, "tighten": True})).build()
    assert removed(tl) == [(1.95, 6.0, "dead air after a reaction")]
    (p,) = tl.pieces
    assert (p.src_in_f, p.tl_dur) == (15, 43)            # 0.5 s -> frame 15; 1.6 + 0.35 s -> frame 58


def test_reaction_in_the_middle_loses_the_dead_air_on_both_sides(fake):
    fake.add("C001", 12.0, [], loud=[(2.0, 3.0)])
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 6.0, "tighten": True})).build()
    assert removed(tl) == [(0.5, 1.75, "dead air before a reaction"), (3.35, 6.0, "dead air after a reaction")]
    (p,) = tl.pieces
    assert (p.src_in_f, p.tl_dur) == (52, 48)


def test_wordless_range_with_no_reaction_is_kept_whole(fake):
    fake.add("C001", 12.0, [])
    tl = fake.builder(plan({"clip": "C001", "in": 0.5, "out": 6.0, "tighten": True})).build()
    assert tl.removed == []
    assert (tl.pieces[0].src_in_f, tl.pieces[0].tl_dur) == (15, 165)


TALK = [(1.0, 1.5, "so"), (1.6, 2.0, "today"), (3.5, 4.0, "we"), (4.1, 4.6, "go")]


def test_without_audio_features_pauses_are_cut_on_the_word_times_alone(fake):
    """A clip whose audio could not be measured still loses its pauses: the cut keeps the breath
    (0.12 s) after one word and before the next, 0.10 s before the first and 0.18 s after the last."""
    fake.add("C001", 12.0, words_from(TALK))
    fake.audio["C001"] = no_sound(12.0)
    tl = fake.builder(plan({"clip": "C001", "in": 0.2, "out": 6.0})).build()
    assert removed(tl) == [(0.2, 0.9, "dead air before first word"), (2.12, 3.38, "1.5s pause"),
                           (4.78, 6.0, "dead air after last word")]
    assert [(p.src_in_f, p.tl_dur) for p in tl.pieces] == [(27, 37), (101, 42)]


def test_low_confidence_um_with_no_audio_to_check_it_against_is_not_cut(fake):
    """With nothing to hear, a 0.2-confidence "um" cannot be shown to have been said: it stays."""
    words = words_from(TALK[:2]) + words_from([(2.1, 2.4, "um")], prob=0.2) + words_from([(2.5, 3.0, "we")])
    fake.add("C001", 12.0, words)
    fake.audio["C001"] = no_sound(12.0)
    b = fake.builder(plan({"clip": "C001", "in": 0.9, "out": 3.2}))
    tl = b.build()
    assert tl.removed == [] and [w.text for w in tl.pieces[0].words] == ["so", "today", "um", "we"]
    assert b._is_filler(words[2]) is False and b._is_filler(words[2], no_sound(12.0)) is False
    words[2].prob = 0.5                                   # at the confidence limit it is taken at its word
    assert b._is_filler(words[2]) is True


def test_voice_is_not_followed_past_a_word_when_there_is_no_audio():
    from roughcut.build import Builder
    assert Builder._speech_end(no_sound(5.0), 2.0, -40.0) == 2.0
    assert Builder._speech_start(no_sound(5.0), 2.0, -40.0) == 2.0


def test_filler_too_tightly_wrapped_to_cut_cleanly_is_left_in(fake):
    """An "um" in a 0.37 s gap. On even silence there is 0.13 s to take out between the two breaths.
    When the only quiet moments sit closer together than 0.12 s, nothing is cut: a removal that
    short is a glitch, not an edit."""
    words = words_from([(1.0, 2.0, "walked"), (2.05, 2.3, "um"), (2.37, 3.0, "today")])
    item = {"clip": "C001", "in": 0.95, "out": 3.1, "snap": False}
    fake.add("C001", 6.0, words, speech_spans=[(1.0, 2.0), (2.37, 3.0)])
    tl = fake.builder(plan(item)).build()
    assert removed(tl) == [(2.12, 2.25, "filler um")]
    assert [(p.src_in_f, p.tl_dur) for p in tl.pieces] == [(28, 36), (67, 26)]

    voice = fake.audio["C001"].voice_db
    voice[200:237] = -50.0                   # room tone in the gap ...
    voice[215:217] = -96.0                   # ... with one dip at 2.16 s
    voice[224:226] = -96.0                   # ... and another at 2.25 s
    tl = fake.builder(plan(item)).build()
    assert tl.removed == [] and [(p.src_in_f, p.tl_dur) for p in tl.pieces] == [(28, 65)]


# ------------------------------------------------------------------------------- possible fillers

SLOW_I = [(1.0, 1.45, "so"), (1.5, 2.0, "today"), (2.3, 3.1, "I"), (3.1, 3.6, "think")]
TWICE = [{"clip": "C001", "in": 0.8, "out": 3.8}, {"clip": "C001", "in": 0.8, "out": 3.8, "allow_repeat": True}]


def _slow_i(fake, hum):
    fake.add("C001", 8.0, words_from(SLOW_I))
    fake.analyses["C001"].hums = [(*hum, 120.0)]
    return fake.builder(plan(*TWICE)).build()


@pytest.mark.parametrize("hum,frames", [((2.3, 2.9), [48, 145]), ((2.75, 3.1), [61, 158])], ids=["start", "end"])
def test_possible_filler_is_noted_once_however_often_the_clip_is_used(fake, hum, frames):
    """A steady stretch filling the start (or end) of a word four times too long for its letters.
    Two items play it: one entry in the report, and a marker on each place it is heard."""
    tl = _slow_i(fake, hum)
    assert tl.filler_checks == [FillerCheck("C001", hum[0], hum[1], "I")]
    assert tl.removed == []
    marks = [m for m in tl.markers if "possible filler" in m.note]
    assert [m.tl_frame for m in marks] == frames
    assert marks[0].note == f"REVIEW: possible filler inside “I” (C001 {hum[0]:.2f}–{hum[1]:.2f}s), left in"


@pytest.mark.parametrize("hum", [(2.5, 2.9), (2.3, 2.55)], ids=["middle-of-the-word", "a-third-of-the-word"])
def test_steady_stretch_that_is_just_the_vowel_of_a_slow_word_is_not_noted(fake, hum):
    """In the middle of the word it is the word's own vowel; at its edge but under 40% of the word,
    it is too little to be a filler run into it."""
    tl = _slow_i(fake, hum)
    assert tl.filler_checks == [] and tl.removed == [] and tl.markers == []


# ------------------------------------------------------------------------------- anchors and cues

ONE = {"clip": "C001", "in": 1.0, "out": 4.0, "snap": False}      # 75 frames at 25 fps


@pytest.fixture
def pal(fake):
    fake.add("C001", 20.0, [], rate="25")
    return fake


def errors(fake, plan_dict) -> list[str]:
    with pytest.raises(BuildError) as e:
        fake.builder(plan_dict).build()
    return e.value.errors


def test_element_at_finds_the_element_under_a_frame(pal):
    tl = pal.builder(plan(ONE, {"black": 1.0}, {"clip": "C001", "in": 6.0, "out": 8.0, "snap": False})).build()
    first, black, last = tl.elements
    assert [tl.element_at(f) for f in (0, 74)] == [first, first]
    assert [tl.element_at(f) for f in (75, 99)] == [black, black] and isinstance(black, Black)
    assert [tl.element_at(f) for f in (100, 149)] == [last, last]
    assert tl.element_at(150) is last and tl.element_at(10_000) is last       # at or past the end: the last one
    assert tl.element_at(-1) is None
    assert tl.secs(75) == 3.0 and tl.duration == 6.0


def test_timeline_anchor_past_the_end_is_an_error_and_at_the_end_is_the_last_frame(pal):
    assert errors(pal, plan(ONE, markers=[{"at": {"tl": 3.5}, "note": "x"}])) == \
        ["markers[1]: timeline time 3.50s is past the end (3.00s)"]
    tl = pal.builder(plan(ONE, markers=[{"at": {"tl": 3.0}, "note": "x"}])).build()
    assert tl.total_frames == 75 and [m.tl_frame for m in tl.markers] == [74]


def test_anchor_to_an_item_that_is_not_there_is_an_error(pal):
    assert errors(pal, plan(ONE, markers=[{"at": {"item": 7}, "note": "x"}])) == \
        ["markers[1]: item 7 does not exist or was removed entirely"]


def test_label_is_cut_off_at_the_end_of_the_timeline_and_cannot_start_there(pal):
    tl = pal.builder(plan(ONE, labels=[{"text": "x", "at": {"tl": 2.0}, "dur": 2.5}])).build()
    assert [(o.tl_start, o.tl_dur) for o in tl.overlays] == [(50, 25)]          # 2.5 s asked, 1 s left
    assert errors(pal, plan(ONE, labels=[{"text": "x", "at": {"tl": 3.0}}])) == \
        ["labels[1]: starts at the very end of the timeline"]


def test_unknown_label_style_is_reported_per_label(pal):
    errs = errors(pal, plan(ONE, labels=[{"text": "a", "at": {"tl": 1.0}, "style": "nope"},
                                          {"text": "b", "at": {"tl": 1.5}, "style": "nope"}]))
    assert len(errs) == 2
    assert errs[0].startswith("labels[1]: unknown label style 'nope'") and errs[1].startswith("labels[2]: ")


def test_custom_captions_sit_on_their_anchor_frame_and_stop_with_the_timeline(pal):
    tl = pal.builder(plan(ONE, captions=[{"text": "hello", "at": {"tl": 1.0}, "dur": 1.5},
                                          {"text": "bye", "at": {"clip": "C001", "t": 3.49}, "dur": 2.0}])).build()
    assert [(c.start, c.end, c.text) for c in tl.captions] == [(1.0, 2.5, "hello"), (2.48, 3.0, "bye")]
    # one that cannot be placed is an error, like any other anchor
    assert errors(pal, plan(ONE, captions=[{"text": "late", "at": {"tl": 9.0}}])) == \
        ["captions: timeline time 9.00s is past the end (3.00s)"]


def test_no_words_no_caption_lines():
    assert chunk_captions([], max_words=6, max_seconds=4.0) == []


def test_timeline_rate_that_is_not_a_rate_is_refused(pal):
    assert errors(pal, plan(ONE, timeline={"fps": "fast"})) == ["timeline fps 'fast' is not a frame rate"]


def test_missing_source_file_is_named_with_its_item(pal):
    pal.project.sources[0].missing = True
    assert errors(pal, plan(ONE)) == ["item 1: C001 file is missing (/x/C001.mov)"]


def test_build_timeline_builds_a_black_only_plan_at_the_project_rate(pal):
    tl = build_timeline(pal.project, Plan.from_dict(plan({"black": 1.0}, {"black": 0.01})))
    assert tl.rate == Fraction(25)
    assert [(e.tl_start, e.tl_dur) for e in tl.elements] == [(0, 25), (25, 1)]     # never shorter than a frame


def _wav(path, seconds=2.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))


@pytest.fixture
def song(pal):
    if not shutil.which("ffprobe"):
        pytest.skip("needs ffprobe")
    root = pal.project.workspace.root
    _wav(root / "music" / "sub" / "Happy Song.wav")
    (root / "music" / "sub" / "happy notes.txt").write_text("not music")
    pal.project.workspace.settings.music_dirs = ["missing-folder", "music"]
    return pal


def test_music_is_found_by_part_of_its_name_and_stops_when_the_file_runs_out(song):
    tl = song.builder(plan(ONE, music=[{"file": "happy"}])).build()
    (m,) = tl.music
    assert (m.file.name, m.tl_start, m.tl_dur, m.file_in, m.gain_db) == ("Happy Song.wav", 0, 50, 0.0, -18.0)
    assert tl.warnings == ["music[1]: Happy Song.wav is shorter than its span; it stops 1.0s early"]


def test_music_between_two_anchors_starts_and_ends_on_their_frames(song):
    tl = song.builder(plan(ONE, music=[{"file": "happy", "from": {"tl": 0.52}, "to": {"tl": 1.52},
                                        "file_in": 0.5, "gain_db": -12}])).build()
    (m,) = tl.music
    assert (m.tl_start, m.tl_dur, m.file_in, m.gain_db) == (13, 25, 0.5, -12.0)
    assert tl.warnings == []


@pytest.mark.parametrize("music,error", [
    ({"file": "nothere.wav"}, "music[1]: file 'nothere.wav' not found (searched music_dirs in roughcut.toml)"),
    ({"file": "happy", "from": {"tl": 2.0}, "to": {"tl": 1.0}}, "music[1]: ends before it starts"),
    ({"file": "happy", "file_in": 2.0}, "music[1]: ends before it starts"),          # nothing left of the file
    ({"file": "happy", "from": {"tl": 9.0}}, "music[1].from: timeline time 9.00s is past the end (3.00s)"),
    ({"file": "happy", "to": {"tl": 9.0}}, "music[1].to: timeline time 9.00s is past the end (3.00s)"),
])
def test_music_that_cannot_be_placed_is_a_numbered_error(song, music, error):
    assert errors(song, plan(ONE, music=[music])) == [error]


def test_music_given_as_a_path_is_used_as_it_is(song):
    root = song.project.workspace.root
    _wav(root / "theme.wav", seconds=1.0)
    for name in ("theme.wav", str(root / "theme.wav")):                # relative to the workspace, or absolute
        tl = song.builder(plan(ONE, music=[{"file": name}])).build()
        assert (tl.music[0].file, tl.music[0].tl_dur) == (root / "theme.wav", 25)
    song.project.workspace.settings.music_dirs = [str(root / "music")]   # a music folder may be absolute too
    assert song.builder(plan(ONE, music=[{"file": "happy"}])).build().music[0].file.name == "Happy Song.wav"


def test_clip_that_could_not_be_analysed_is_named_with_the_reason(pal):
    from roughcut.analyze import record_error
    record_error(pal.project, pal.project.sources[0], "no video stream")
    b = pal.builder(plan(ONE))
    b._analysis = {}                                       # nothing loaded yet, as in a real build
    with pytest.raises(BuildError) as e:
        b.build()
    assert e.value.errors == ["item 1: C001 could not be analysed (no video stream); take it out of the plan"]


def test_possible_filler_marker_goes_only_on_pieces_of_its_own_clip(fake):
    fake.add("C002", 10.0, [])
    fake.add("C001", 8.0, words_from(SLOW_I))
    fake.analyses["C001"].hums = [(2.3, 2.9, 120.0)]
    tl = fake.builder(plan({"clip": "C002", "in": 2.0, "out": 4.0}, {"clip": "C001", "in": 0.8, "out": 2.1},
                           {"clip": "C001", "in": 2.2, "out": 3.8, "allow_repeat": True})).build()
    marks = [m.tl_frame for m in tl.markers if "possible filler" in m.note]
    third = tl.pieces[-1]
    assert marks == [third.tl_start + round((2.3 - third.src_in) * float(tl.rate))]

