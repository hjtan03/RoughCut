"""A separate mic's recording in the timeline: its own clip under the picture, the camera muted."""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from roughcut import fcpxml, micsync, report
from roughcut.micsync import MicUse

from .conftest import media_info, words_from

ITEM = {"clip": "C001", "in": 1.0, "out": 5.0, "tighten": False, "snap": False}
WORDS = [(1.2, 1.6, "hello"), (2.0, 2.6, "there"), (3.0, 3.5, "again")]


def audio_info(path: Path, duration: float = 120.0):
    info = media_info(duration=duration, path=str(path))
    info.has_video, info.width, info.height = False, 0, 0
    return info


def use(tmp_path, offset=17.3, **kw) -> MicUse:
    f = tmp_path / "REC001.wav"
    return MicUse(f, audio_info(f), offset, **{"lufs": -24.0, "peak": -6.0, **kw})


def with_mic(fake, monkeypatch, found, why="", name="REC001.wav"):
    monkeypatch.setattr(micsync, "timeline_use", lambda project, src, a: (found, name if (found or why) else "", why))


def clips(tl, tmp_path):
    root = ET.parse(fcpxml.write(tl, tmp_path / "t.fcpxml")).getroot()
    spine = root.find("./library/event/project/sequence/spine")
    return root, list(spine)


def seconds(text: str) -> Fraction:
    return Fraction(text.rstrip("s"))


def test_a_talking_piece_plays_the_mic_and_the_camera_clip_is_muted(fake, monkeypatch, tmp_path):
    fake.add("C001", 10.0, words_from(WORDS))
    with_mic(fake, monkeypatch, use(tmp_path))
    tl = fake.builder({"items": [ITEM]}).build()
    (pc,) = tl.pieces
    assert pc.mic is not None

    root, (camera,) = clips(tl, tmp_path)
    assert camera.find("adjust-volume").get("amount") == "-96.0dB"  # still there, silent
    (mic,) = camera.findall("asset-clip")
    assert mic.get("lane") == "-3" and mic.get("audioRole") == "dialogue"
    assert mic.get("name").startswith("mic · C001")
    # As long as the piece, and it starts where the piece does (offsets inside a clip are in its source time).
    assert mic.get("duration") == camera.get("duration") and mic.get("offset") == camera.get("start")
    # The spot in the audio file: clip time + offset, on the timeline's frame grid, within half a frame.
    rate = tl.rate
    start = seconds(mic.get("start"))
    assert (start * rate).denominator == 1
    assert abs(float(start) - (pc.src_in + 17.3)) <= 0.5 / float(rate) + 1e-9
    # The mic's file is an audio asset that starts at 0, like music and the voiceover.
    asset = next(a for a in root.iter("asset") if a.get("id") == mic.get("ref"))
    assert asset.get("hasAudio") == "1" and asset.get("hasVideo") is None and asset.get("start") == "0s"
    fcpxml.verify(tmp_path / "t.fcpxml", tl)  # raises when the file does not hold together


def test_the_file_with_a_mic_clip_is_valid_fcpxml(fake, monkeypatch, tmp_path):
    dtd_path = os.environ.get("ROUGHCUT_FCPXML_DTD")
    if not dtd_path:
        pytest.skip("set ROUGHCUT_FCPXML_DTD to validate against Apple's DTD")
    from lxml import etree

    fake.add("C001", 10.0, words_from(WORDS))
    with_mic(fake, monkeypatch, use(tmp_path, lufs=-20.0))
    plan = {"items": [{**ITEM, "review": "check this"}, {**ITEM, "in": 5.5, "out": 8.0}]}
    tl = fake.builder(plan).build()
    path = fcpxml.write(tl, tmp_path / "t.fcpxml")
    dtd = etree.DTD(open(dtd_path))
    assert dtd.validate(etree.parse(str(path))), dtd.error_log.filter_from_errors()


def test_the_level_is_measured_on_the_mic_and_put_on_the_mic_clip(fake, monkeypatch, tmp_path):
    fake.add("C001", 10.0, words_from(WORDS))
    fake.analyses["C001"].speech_lufs, fake.analyses["C001"].true_peak = -30.0, -12.0  # the camera: far away
    with_mic(fake, monkeypatch, use(tmp_path, lufs=-20.0, peak=-8.0))
    tl = fake.builder({"items": [ITEM]}).build()
    g = tl.gains["C001 (mic)"]
    assert "C001" not in tl.gains  # nothing in this edit plays the camera, so its level is not listed
    assert (g.lufs, g.peak, g.gain_db, g.mic) == (-20.0, -8.0, 4.0, "REC001.wav")  # to -16 from the mic's -20
    _, (camera,) = clips(tl, tmp_path)
    (mic,) = camera.findall("asset-clip")
    assert mic.find("adjust-volume").get("amount") == "4.0dB"
    assert camera.find("adjust-volume").get("amount") == "-96.0dB"
    text = "\n".join(report.loudness_lines(tl))
    assert "| C001 (mic) | -20.0 LUFS | -8.0 dBTP | +4.0 dB |" in text and "measured on the separate mic" in text


def test_every_piece_of_a_tightened_clip_gets_its_own_stretch_of_the_mic(fake, monkeypatch, tmp_path):
    spec = [(1.0, 1.5, "one"), (1.6, 2.2, "two"), (6.0, 6.5, "three"), (6.6, 7.2, "four")]
    fake.add("C001", 10.0, words_from(spec))
    with_mic(fake, monkeypatch, use(tmp_path, offset=40.0))
    tl = fake.builder({"items": [{"clip": "C001", "in": 0.8, "out": 7.5}]}).build()
    assert len(tl.pieces) == 2  # the pause between "two" and "three" is cut
    _, spine = clips(tl, tmp_path)
    for pc, camera in zip(tl.pieces, spine):
        (mic,) = camera.findall("asset-clip")
        assert abs(float(seconds(mic.get("start"))) - (pc.src_in + 40.0)) <= 0.5 / float(tl.rate) + 1e-9
        assert mic.get("duration") == camera.get("duration")


def test_clock_drift_moves_the_mic_with_the_clip(tmp_path):
    u = use(tmp_path, offset=100.0, drift_ppm=50.0, mid=600.0)
    assert u.at(600.0) == pytest.approx(700.0)  # exact in the middle of what was matched
    assert u.at(1200.0) == pytest.approx(1300.03)  # 50 millionths of 600 s later: 30 ms
    assert u.at(0.0) == pytest.approx(99.97)


@pytest.mark.parametrize(
    "why",
    [
        "the camera's audio is cleaner",
        "it carries a start time of its own (19.1 h, a recorder's clock). Resolve places such a file by that time",
        "`mic_in_timeline` is off in roughcut.toml",
    ],
)
def test_a_mic_that_does_not_qualify_leaves_the_timeline_as_it_was(fake, monkeypatch, tmp_path, why):
    fake.add("C001", 10.0, words_from(WORDS))
    with_mic(fake, monkeypatch, None, why)
    tl = fake.builder({"items": [ITEM]}).build()
    plain = fake.builder({"items": [ITEM]})
    monkeypatch.setattr(micsync, "timeline_use", lambda project, src, a: (None, "", ""))
    plain_tl = plain.build()
    a = fcpxml.write(tl, tmp_path / "a.fcpxml").read_text()
    b = fcpxml.write(plain_tl, tmp_path / "b.fcpxml").read_text()
    assert a == b and 'lane="-3"' not in a
    text = "\n".join(report.mic_lines(tl))
    assert f"| C001 | REC001.wav | the camera | {why} |" in text
    assert "To go back" not in text  # nothing to go back from
    assert report.mic_lines(plain_tl) == []


def test_a_piece_the_mic_does_not_reach_and_a_muted_item_keep_the_camera(fake, monkeypatch, tmp_path):
    fake.add("C001", 30.0, words_from([*WORDS, (21.0, 21.5, "late")]))
    fake.analyses["C001"].speech_lufs, fake.analyses["C001"].true_peak = -26.0, -20.0  # as the camera heard it
    f = tmp_path / "REC001.wav"
    short = MicUse(f, audio_info(f, duration=25.0), 17.3, lufs=-20.0, peak=-8.0)  # ends 7.7 s into the clip
    with_mic(fake, monkeypatch, short)
    plan = {
        "items": [
            ITEM,
            {**ITEM, "in": 20.0, "out": 23.0},  # past the end of the audio file
            {**ITEM, "volume_db": -96},  # muted in the plan: nothing is heard, so nothing is added
        ]
    }
    tl = fake.builder(plan).build()
    assert [p.mic is not None for p in tl.pieces] == [True, False, False]
    _, spine = clips(tl, tmp_path)
    assert [len(c.findall("asset-clip")) for c in spine] == [1, 0, 0]
    # The piece the mic does not reach is heard from the camera, at the camera's own level (-26 to -16),
    # not the mic's (-20 to -16); the muted one stays muted.
    assert spine[0].find("asset-clip").find("adjust-volume").get("amount") == "4.0dB"
    assert spine[1].find("adjust-volume").get("amount") == "10.0dB"
    assert spine[2].find("adjust-volume").get("amount") == "-96.0dB"
    text = "\n".join(report.loudness_lines(tl))
    assert "| C001 | -26.0 LUFS | -20.0 dBTP | +10.0 dB |" in text and "| C001 (mic) | -20.0 LUFS |" in text


def test_under_a_voiceover_line_the_camera_plays_lowered_as_before(fake, monkeypatch, tmp_path):
    """There the clip is a picture and the sound of its place; the mic is for the clip's own talking."""
    from roughcut.voiceover import VoiceLine

    fake.add("C001", 20.0, words_from(WORDS))
    fake.analyses["C001"].speech_lufs, fake.analyses["C001"].true_peak = -26.0, -20.0
    with_mic(fake, monkeypatch, use(tmp_path, lufs=-20.0, peak=-8.0))
    plan = {"items": [ITEM, {"clip": "C001", "in": 8.0, "out": 12.0, "vo": 1}]}
    b = fake.builder(plan)
    b.voice = {1: VoiceLine(number=1, text="the best tofu ever", seconds=3.0)}
    tl = b.build()
    talk, picture = tl.pieces
    assert talk.mic is not None and not talk.under_voice
    assert picture.under_voice and picture.mic is None
    duck = fake.project.workspace.settings.voiceover_duck_db
    assert picture.volume_db == round(10.0 + duck, 1)  # the camera's gain, lowered: what it was without a mic
    _, spine = clips(tl, tmp_path)
    assert len(spine[0].findall("asset-clip")) == 1  # the mic, under the talking
    assert 'lane="-3"' not in ET.tostring(spine[1], encoding="unicode")  # no mic under the picture
    assert spine[1].find("adjust-volume").get("amount") == f"{10.0 + duck:.1f}dB"


def test_a_clip_that_is_only_under_voiceover_lines_says_so(fake, monkeypatch, tmp_path):
    from roughcut.voiceover import VoiceLine

    fake.add("C001", 20.0, words_from(WORDS))
    fake.analyses["C001"].speech_lufs, fake.analyses["C001"].true_peak = -26.0, -20.0
    with_mic(fake, monkeypatch, use(tmp_path, lufs=-40.0, peak=-30.0))  # so quiet that its gain hits the limit
    b = fake.builder({"items": [{"clip": "C001", "in": 8.0, "out": 12.0, "vo": 1}]})
    b.voice = {1: VoiceLine(number=1, text="the best tofu ever", seconds=3.0)}
    tl = b.build()
    assert all(p.mic is None for p in tl.pieces)
    # Nothing plays the mic, so its level and the warning about it are not in the report: only the camera's.
    assert list(tl.gains) == ["C001"] and not any("(mic" in w for w in tl.warnings)
    text = "\n".join(report.mic_lines(tl))
    assert "| C001 | REC001.wav | the camera | in this edit it is only under voiceover lines, or muted |" in text


def test_the_report_says_which_clips_play_the_mic_and_how_to_go_back(fake, monkeypatch, tmp_path):
    fake.add("C001", 10.0, words_from(WORDS))
    with_mic(fake, monkeypatch, use(tmp_path))
    tl = fake.builder({"items": [ITEM]}).build()
    text = "\n".join(report.mic_lines(tl))
    assert "## Separate mic" in text
    assert "| C001 | REC001.wav | **the mic** | the camera clip is still there, muted |" in text
    assert "delete the mic clip and set the camera clip's volume to 0" in text
    assert "mic_in_timeline = false" in text
    assert "Not seen in Resolve yet" in text and "watch the mouth" in text


# ------------------------------------------------------------------ which mics qualify


class _Analysis:
    def __init__(self, words=True):
        self.words = words_from(WORDS) if words else []
        self.speech = [(1.0, 4.0)]


def linked(fake, tmp_path, monkeypatch, start=0.0, **link):
    """A project whose clip C001 has a mic lined up in its cache, without any media."""
    src = fake.add("C001", 10.0, words_from(WORDS))
    wav = tmp_path / "REC001.wav"
    wav.write_bytes(b"RIFF")
    folder = fake.project.workspace.cache_dir / src.key
    folder.mkdir(parents=True)
    data = {
        "mic": str(wav),
        "offset": 17.3,
        "score": 9.0,
        "lead": 3.0,
        "overlap": 10.0,
        "fine": True,
        "transcribe_from": "mic",
        **link,
    }
    full = {**micsync.asdict(micsync.Link()), **data}
    (folder / "mic.json").write_text(json.dumps({"link": full}))
    monkeypatch.setattr(micsync.media, "probe", lambda p, need_video=False: audio_info(Path(p)))
    monkeypatch.setattr(micsync.media, "recorder_start", lambda p: start)
    monkeypatch.setattr(micsync.media, "true_peak", lambda p, start=None, duration=None: -7.5)
    return src


def test_the_mic_that_was_transcribed_qualifies(fake, tmp_path, monkeypatch):
    src = linked(fake, tmp_path, monkeypatch)
    found, name, why = micsync.timeline_use(fake.project, src, _Analysis())
    assert found is not None and (name, why) == ("REC001.wav", "")
    assert (found.offset, found.peak, found.mid) == (17.3, -7.5, 5.0)
    assert found.covers(0.0, 10.0) and not found.covers(0.0, 110.0)


def test_a_recorder_with_its_own_start_time_is_held_back_and_says_so(fake, tmp_path, monkeypatch):
    src = linked(fake, tmp_path, monkeypatch, start=19.1 * 3600)
    found, name, why = micsync.timeline_use(fake.project, src, _Analysis())
    assert found is None and name == "REC001.wav"
    assert "start time of its own (19.1 h" in why and "has not been seen in an import" in why


@pytest.mark.parametrize(
    "link, words, setting, reason",
    [
        (
            {"transcribe_from": "camera", "why": "the camera's audio is cleaner"},
            True,
            True,
            "camera's audio is cleaner",
        ),
        ({}, False, True, "nobody talks in this clip"),
        ({}, True, False, "`mic_in_timeline` is off"),
    ],
)
def test_the_camera_stays_when_it_was_the_better_one_nobody_talks_or_the_setting_is_off(
    fake, tmp_path, monkeypatch, link, words, setting, reason
):
    src = linked(fake, tmp_path, monkeypatch, **link)
    fake.project.workspace.settings.mic_in_timeline = setting
    found, name, why = micsync.timeline_use(fake.project, src, _Analysis(words))
    assert found is None and name == "REC001.wav" and reason in why


def test_a_clip_with_no_mic_lined_up_has_nothing_to_say(fake, tmp_path):
    src = fake.add("C001", 10.0, words_from(WORDS))
    assert micsync.timeline_use(fake.project, src, _Analysis()) == (None, "", "")
