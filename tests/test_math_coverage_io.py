"""What the FCPXML writer puts in the file for labels, music and gaps, what its self-check says
about a damaged file, and how the audio measures and the word refit behave when there is nothing
to measure."""

from __future__ import annotations

import wave
import xml.etree.ElementTree as ET
from fractions import Fraction

import numpy as np
import pytest

from roughcut import audio, fcpxml
from roughcut import transcribe as tr
from roughcut.build import MusicCue

from . import fcpxml_reader
from .conftest import media_info, words_from
from .test_math_coverage import ONE, _wav, no_sound, plan


@pytest.fixture
def pal(fake):
    fake.add("C001", 20.0, [], rate="25")
    return fake


# ------------------------------------------------------------------------------- FCPXML


@pytest.fixture
def written(pal, tmp_path):
    tl = pal.builder(
        plan(
            ONE,
            {"black": 1.0, "why": "beat"},
            {"clip": "C001", "in": 6.0, "out": 8.0, "snap": False},
            labels=[
                {"text": "one", "at": {"tl": 0.4}, "dur": 2.0},
                {"text": "two", "at": {"tl": 1.0}, "dur": 1.0},
                {"text": "three", "at": {"tl": 3.2}, "dur": 1.0},
                {"text": "not rendered", "at": {"tl": 5.0}, "dur": 0.5},
            ],
        )
    ).build()
    for ov in tl.overlays[:3]:
        ov.file = tmp_path / "labels" / "shared.mov"
    song = tmp_path / "song.wav"
    info = media_info(duration=30.0, path=str(song))
    tl.music = [MusicCue(1, song, info, 10, 40, 0.52, -18.0), MusicCue(2, song, info, 110, 30, 0.0, -9.5)]
    return tl, fcpxml.write(tl, tmp_path / "t.fcpxml")


def test_labels_and_music_hang_off_the_clip_under_their_first_frame(written):
    tl, path = written
    root = ET.parse(path).getroot()
    spine = root.find("./library/event/project/sequence/spine")
    first, gap, last = list(spine)
    assert (gap.tag, gap.get("name"), gap.get("offset"), gap.get("start"), gap.get("duration")) == (
        "gap",
        "black · beat",
        "3s",
        "0s",
        "1s",
    )
    assert (last.get("offset"), last.get("start"), last.get("duration")) == ("4s", "6s", "2s")

    # Two labels overlap, so the second goes one lane up; offsets are in the host clip's own time
    # (the clip starts at source 1 s, so timeline 0.4 s is 7/5 s).
    kids = [(c.get("name"), c.get("lane"), c.get("offset"), c.get("duration")) for c in first.findall("asset-clip")]
    assert kids == [
        ("label · one", "1", "7/5s", "2s"),
        ("label · two", "2", "2s", "1s"),
        ("music · song", "-1", "7/5s", "8/5s"),
    ]
    assert [(c.get("name"), c.get("lane"), c.get("offset")) for c in gap.findall("asset-clip")] == [
        ("label · three", "1", "1/5s")
    ]  # lane 1 is free again; a gap's own time starts at 0
    (music2,) = last.findall("asset-clip")
    assert (music2.get("offset"), music2.get("start"), music2.get("duration")) == ("32/5s", "0s", "6/5s")
    assert music2.find("adjust-volume").get("amount") == "-9.5dB"
    assert first.findall("asset-clip")[2].get("start") == "13/25s"  # file_in 0.52 s, on the frame grid


def test_a_file_used_twice_is_one_asset_and_a_label_with_no_file_is_left_out(written):
    tl, path = written
    read = fcpxml_reader.read(path)
    names = sorted(a.get("name") for a in read["assets"].values())
    assert names == ["C001.mov", "shared.mov", "song.wav"]
    assert not [p for p in read["placed"] if "not rendered" in p.name]
    on_timeline = {p.name: (p.tl_start, p.duration) for p in read["placed"] if p.lane}
    assert on_timeline["label · three"] == (Fraction(16, 5), Fraction(1))
    assert on_timeline["label · two"] == (Fraction(1), Fraction(1))
    song = next(a for a in read["assets"].values() if a.get("name") == "song.wav")
    assert (song.get("duration"), song.get("hasAudio"), song.get("hasVideo")) == ("30s", "1", None)


def _damage(path, fn):
    text = path.read_text()
    tree = ET.ElementTree(ET.fromstring(text.split("<!DOCTYPE fcpxml>\n", 1)[1]))
    fn(tree.getroot())
    tree.write(path, encoding="unicode")


def _spine(root):
    return root.find("./library/event/project/sequence/spine")


@pytest.mark.parametrize(
    "damage,problem",
    [
        (lambda r: _spine(r)[1].set("offset", "76/25s"), "black · beat: offset 76/25 != expected 3"),
        (lambda r: _spine(r)[2].set("duration", "101/50s"), "offset/duration not on the timeline frame grid"),
        (lambda r: _spine(r)[2].set("offset", "201/50s"), "offset/duration not on the timeline frame grid"),
        (lambda r: _spine(r)[1].attrib.pop("duration"), "black · beat: offset/duration not on the timeline frame grid"),
        (lambda r: _spine(r)[0].set("ref", "r99"), "dangling ref r99"),
        (lambda r: _spine(r)[0].find("asset-clip").set("ref", "r99"), "label · one: dangling ref"),
        (lambda r: r.find(".//sequence").set("duration", "7s"), "spine ends at 6 but sequence duration is 7"),
    ],
    ids=[
        "gap-in-the-spine",
        "duration-off-grid",
        "offset-off-grid",
        "no-duration",
        "clip-without-asset",
        "label-without-asset",
        "wrong-total",
    ],
)
def test_self_check_names_what_is_wrong_with_a_damaged_file(written, damage, problem):
    tl, path = written
    fcpxml.verify(path, tl)  # as written, it passes
    _damage(path, damage)
    with pytest.raises(fcpxml.FCPXMLCheckError) as e:
        fcpxml.verify(path, tl)
    assert str(e.value).startswith("FCPXML self-check failed:\n  ") and problem in str(e.value)


def test_self_check_refuses_a_file_with_no_spine(written):
    tl, path = written
    _damage(path, lambda r: r.find(".//sequence").remove(_spine(r)))
    with pytest.raises(fcpxml.FCPXMLCheckError) as e:
        fcpxml.verify(path, tl)
    assert str(e.value) == "no spine written"


# ------------------------------------------------------------------------------- audio


def test_every_measure_of_a_clip_with_no_sound_is_empty_not_an_error():
    feat = no_sound(5.0)
    assert feat.n == 0 and feat.idx(3.0) == 0
    assert feat.silent().tolist() == [] and feat.silent_runs(0.0, 5.0, 0.3) == []
    assert feat.quietest(1.0, 2.0) == 1.0
    assert feat.voiced_run(0.0, 5.0, -40.0) == 0.0 and feat.loud_fraction(0.0, 5.0, -40.0) == 0.0
    assert feat.speech_level() == -30.0 and feat.quiet_threshold() == -52.0
    assert audio.loud_events(feat, [(1.0, 2.0)]) == []
    assert audio.find_hums(np.zeros(16000, np.float32), feat) == []
    assert audio.intervals(np.zeros(0, bool)) == []
    assert [len(x) for x in audio._pitch_track(np.zeros(0, np.float32))] == [0, 0, 0]


def test_a_range_of_no_length_measures_as_nothing():
    feat = audio.silent_features(2.0)
    feat.voice_db[50:150] = -20.0
    feat.total_db[50:150] = -20.0
    assert feat.silent_runs(1.0, 1.0, 0.0) == [] and feat.silent_runs(1.5, 1.0, 0.0) == []
    assert feat.quietest(1.2, 1.2) == 1.2 and feat.quietest(1.4, 1.0) == 1.4
    assert feat.voiced_run(1.0, 1.0, -40.0) == 0.0 and feat.loud_fraction(1.0, 1.0, -40.0) == 0.0
    assert audio.find_hums(np.zeros(0, np.float32), feat) == []
    # and a real range reads the frames it covers, both ends included
    assert feat.voiced_run(0.0, 2.0, -40.0) == pytest.approx(1.0)
    assert feat.voiced_run(1.0, 1.2, -40.0) == pytest.approx(0.21)
    assert feat.loud_fraction(1.4, 1.59, -30.0) == pytest.approx(0.5)


def test_is_quiet_compares_the_loud_end_of_a_range_with_the_threshold():
    feat = audio.silent_features(2.0)
    feat.voice_db[100:110] = -20.0  # 0.1 s of voice in 1.0-1.5 s: under a fifth of it
    assert feat.is_quiet(1.0, 1.5) and feat.is_quiet(1.0, 1.5, -90.0)
    feat.voice_db[100:120] = -20.0  # 0.2 s: more than a fifth
    assert not feat.is_quiet(1.0, 1.5, -90.0) and feat.is_quiet(1.0, 1.5, -20.0)
    assert feat.is_quiet(1.3, 1.3, -200.0)  # an empty range has nothing loud in it


def test_only_16k_mono_16_bit_wavs_are_read(tmp_path):
    _wav(tmp_path / "8k.wav")
    with pytest.raises(ValueError) as e:
        audio.read_wav(tmp_path / "8k.wav")
    assert str(e.value).endswith("8k.wav must be 16 kHz mono PCM16")


def test_an_empty_wav_analyses_to_zero_frames(tmp_path):
    with wave.open(str(tmp_path / "empty.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
    feat = audio.analyze_wav(tmp_path / "empty.wav")
    assert (feat.n, len(feat.total_db), len(feat.vad), feat.duration) == (0, 0, 0, 0.0)


def test_runs_in_a_mask_are_merged_across_short_gaps_and_filtered_by_length():
    mask = np.zeros(100, bool)
    mask[10:20] = mask[22:30] = mask[50:53] = mask[95:100] = True
    assert audio.intervals(mask) == [(0.1, 0.2), (0.22, 0.3), (0.5, 0.53), (0.95, 1.0)]
    assert audio.intervals(mask, merge_gap_s=0.02) == [(0.1, 0.3), (0.5, 0.53), (0.95, 1.0)]
    assert audio.intervals(mask, min_len_s=0.04, merge_gap_s=0.02) == [(0.1, 0.3), (0.95, 1.0)]
    assert audio.intervals(mask, min_len_s=0.15, merge_gap_s=0.15) == [(0.1, 0.3)]
    assert audio.intervals(mask, min_len_s=0.15, merge_gap_s=0.25) == [(0.1, 0.53)]


def test_features_survive_saving_and_loading(tmp_path):
    feat = audio.silent_features(1.005)
    assert feat.n == 101  # a part frame at the end still counts
    feat.voice_db[10:20] = -20.5
    feat.vad[10:20] = True
    audio.save(feat, tmp_path / "f.npz")
    back = audio.load(tmp_path / "f.npz")
    assert back.duration == 1.005 and back.vad.tolist() == feat.vad.tolist()
    assert back.voice_db.tolist() == feat.voice_db.tolist() and back.total_db.dtype == np.float32


# ------------------------------------------------------------------------------- word refit


def test_refit_without_audio_changes_nothing_but_is_not_tried_again():
    for feat in (None, no_sound(4.0)):
        t = tr.Transcript(words=words_from([(1.0, 2.6, "too")]), segments=[[0]])
        assert tr.refit_words(t, feat) == []
        assert (t.words[0].start, t.words[0].end) == (1.0, 2.6) and t.refit == tr.REFIT_VERSION


def test_refit_keeps_the_longest_sounding_part_when_the_last_is_too_short_to_be_a_word():
    """ "okay [0.5 s] (click)": the word is the 0.4 s of voice, not the 0.03 s at its end."""
    feat = audio.silent_features(4.0)
    for a, b in ((100, 140), (190, 193)):
        feat.voice_db[a:b] = feat.total_db[a:b] = -20.0
    t = tr.Transcript(words=words_from([(1.0, 1.93, "okay")]), segments=[[0]])
    (changed,) = tr.refit_words(t, feat)
    assert changed[1:] == (1.0, 1.93) and (t.words[0].start, t.words[0].end) == (1.0, 1.4)
