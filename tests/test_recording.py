"""From a recording to a re-edit: takes.json applied to the lines, the stages a project goes through,
switching modes, and the whole thing on real (synthesized) voice recordings."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import mode, recording, report, voiceover
from roughcut.build import Black, Piece
from roughcut.cli import main
from roughcut.config import Settings
from roughcut.plan import Plan

from .conftest import ROOT, FakeProject
from .fcpxml_reader import read

RATE = Fraction(30000, 1001)

SCRIPT = """## street
1. Nobody tells you how quiet this street is.
2. I walked it twice before breakfast.
3. Then the shutters went up, all at once.

## market
4. The best tofu ever was four hundred yen.
5. Nobody else was eating it.
6. I still think about that.
"""


# ---------------------------------------------------------------- takes.json on the lines


def recorded_project(tmp_path, takes: dict[int, tuple[float, float] | None], script=SCRIPT, **rows):
    """A project with b-roll, the script, a recording file and a takes.json that puts each line at
    (in, out) of that file, or marks it missing (None)."""
    fake = FakeProject(tmp_path)
    for n in range(1, 8):
        fake.add(f"C00{n}", 30.0, [])
    proj = fake.project
    proj.root.mkdir(parents=True, exist_ok=True)
    voiceover.script_path(proj).write_text(script)
    recording.folder(proj).mkdir()
    audio = recording.folder(proj) / "take.wav"
    audio.write_bytes(b"RIFF")
    lines = {}
    for ln in voiceover.parse_script(script):
        span = takes.get(ln.number, None)
        row = {"state": "missing", "text": recording._text_stamp(ln.text)}
        if span:
            row |= {
                "state": "ok",
                "file": "take.wav",
                "in": span[0],
                "out": span[1],
                "similarity": 1.0,
                "heard": ln.text,
                "takes": 1,
                "words": [[0.1, 0.4, "word"]],
            }
        lines[str(ln.number)] = row | rows.get(f"line{ln.number}", {})
    data = {
        "schema": recording.SCHEMA,
        "recordings": recording.fingerprint(proj),
        "files": [
            {
                "file": "take.wav",
                "key": recording._key(audio),
                "seconds": 90.0,
                "words": 40,
                "lufs": -23.0,
                "peak": -6.0,
            }
        ],
        "lines": lines,
        "unused": [],
    }
    recording.takes_path(proj).write_text(json.dumps(data))
    return fake


def plan_for(*lines: int, extra=()) -> dict:
    items = [{"clip": f"C00{n}", "in": 5.0, "out": 8.0, "vo": n, "why": f"line {n}"} for n in lines]
    return {"items": [*items, *extra]}


def lines_of(fake, plan: dict, settings: Settings | None = None):
    return voiceover.lines_for(fake.project, Plan.from_dict(plan), settings or Settings())


def build(fake, plan: dict, monkeypatch=None):
    b = fake.builder(plan)
    b.voice = voiceover.lines_for(fake.project, b.plan, b.s)
    b._voice_info = lambda file: None  # there is no real audio behind these tests
    return b.build()


def test_a_matched_line_takes_the_length_of_its_take_and_points_at_the_file(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5), 2: (10.0, 11.2)})
    lines = lines_of(fake, plan_for(1, 2))
    one = lines[1]
    assert (one.state, one.seconds, one.file_in, one.file.name) == ("recorded", 4.5, 2.0, "take.wav")
    assert one.words == [(0.1, 0.4, "word")] and one.match == "ok"
    assert lines[2].seconds == pytest.approx(1.2)


def test_the_voice_is_levelled_to_the_dialogue_target_within_the_limits(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    assert lines_of(fake, plan_for(1))[1].gain_db == pytest.approx(-1.0 - -6.0)  # the peak ceiling holds it at +5
    quiet = Settings(loudness_peak_ceiling=0.0, loudness_max_gain=6.0)
    assert lines_of(fake, plan_for(1), quiet)[1].gain_db == 6.0  # -23 to -16 is +7: capped
    assert lines_of(fake, plan_for(1), Settings(normalize_loudness=False))[1].gain_db == 0.0


def test_a_line_nobody_read_is_left_out_once_a_recording_is_matched(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    lines = lines_of(fake, plan_for(1, 2))
    assert (lines[2].use, lines[2].unrecorded, lines[2].state) == ("skip", True, "reserved")
    tl = build(fake, plan_for(1, 2))
    assert [c.line for c in tl.voice] == [1] and [p.item for p in tl.pieces] == [1]
    note = next(n for n in tl.voice_notes if "line 2" in n)
    assert note.startswith("line 2 was not recorded: item 2 left out, the gap is closed")
    assert '{"line": 2, "use": "card", "card": "…"}' in note


def test_a_missing_line_the_plan_shows_as_a_card_keeps_its_pictures(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    plan = plan_for(1, 2) | {"voiceover": [{"line": 2, "use": "card", "card": "Twice. Before breakfast."}]}
    tl = build(fake, plan)
    assert [p.item for p in tl.pieces] == [1, 2] and [c.line for c in tl.voice] == [1]
    assert [(o.text, o.card) for o in tl.overlays] == [("Twice. Before breakfast.", 2)]


def test_without_takes_json_every_line_keeps_its_reserved_time(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    recording.takes_path(fake.project).unlink()
    lines = lines_of(fake, plan_for(1, 2))
    assert {ln.state for ln in lines.values()} == {"reserved"} and lines[2].use == "voice"


def test_a_recording_that_changed_since_the_match_is_not_trusted(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    (recording.folder(fake.project) / "take.wav").write_bytes(b"RIFF-and-more")
    line = lines_of(fake, plan_for(1))[1]
    assert line.state == "reserved" and line.file is None
    assert "the recording of line 1 (take.wav) has gone or changed since it was matched" in line.problem
    assert "roughcut voiceover match t" in line.problem
    tl = build(fake, plan_for(1))
    assert line.problem in tl.warnings


def test_a_line_reworded_after_recording_keeps_its_take_and_says_so(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    voiceover.script_path(fake.project).write_text(SCRIPT.replace("how quiet", "how very quiet"))
    line = lines_of(fake, plan_for(1))[1]
    assert line.state == "recorded" and "was reworded after it was recorded" in line.problem


def test_a_line_added_after_the_match_waits_for_the_next_match(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    voiceover.script_path(fake.project).write_text(SCRIPT + "7. One more thing.\n")
    lines = lines_of(fake, plan_for(1, 7))
    assert lines[7].state == "reserved" and lines[7].use == "voice"
    assert "script line 7 is new since the recording was matched" in lines[7].problem


def test_an_uncertain_take_is_used_with_a_note_to_review(tmp_path):
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)}, line1={"state": "uncertain", "heard": "nobody says it is quiet"})
    tl = build(fake, plan_for(1))
    assert tl.voice[0].match == "uncertain"
    (mark,) = [m for m in tl.markers if m.kind == "review"]
    assert (
        mark.note == "VOICEOVER: is this line 1? Heard: “nobody says it is quiet”"
        and mark.tl_frame == tl.voice[0].tl_start
    )


def test_only_audio_in_the_voiceover_folder_counts_as_a_recording(tmp_path):
    fake = recorded_project(tmp_path, {})
    d = recording.folder(fake.project)
    for name in ("b.M4A", "a.mp3", ".hidden.wav", "notes.txt", "a.mp3.words.json"):
        (d / name).write_bytes(b"x")
    (d / "sub").mkdir()
    assert [p.name for p in recording.files(fake.project)] == ["a.mp3", "b.M4A", "take.wav"]
    before = recording.fingerprint(fake.project)
    (d / "c.wav").write_bytes(b"x")
    assert recording.fingerprint(fake.project) != before


# ---------------------------------------------------------------- the re-edit


def test_after_the_re_edit_every_line_still_has_picture_under_all_of_it(tmp_path):
    """Whatever the readings turned out to last, shorter or longer than the time that was kept,
    each line plays over its own pictures from its first frame to its last."""
    rng = random.Random(11)
    talk = {"clip": "C007", "in": 3.0, "out": 9.0, "why": "on camera"}
    for _ in range(25):
        spans = {n: (10.0 * n, 10.0 * n + rng.uniform(0.9, 11.0)) for n in range(1, 7)}
        fake = recorded_project(tmp_path / f"r{rng.random()}", spans)
        plan = plan_for(1, 2, 3, extra=[talk]) | {}
        plan["items"] += plan_for(4, 5, 6)["items"]
        tl = build(fake, plan)
        assert [c.line for c in tl.voice] == [1, 2, 3, 4, 5, 6]
        for cue in tl.voice:
            want = spans[cue.line][1] - spans[cue.line][0]
            assert cue.tl_dur == pytest.approx(want * float(RATE), abs=1.0)  # the voice keeps its own length
            assert cue.short == 0
            under = [
                e
                for e in tl.elements
                if e.tl_start < cue.tl_start + cue.tl_dur and cue.tl_start < e.tl_start + e.tl_dur
            ]
            assert under and all(isinstance(e, Piece) and cue.line in e.vo for e in under)
        on_camera = next(p for p in tl.pieces if p.clip == "C007")
        assert on_camera.tl_dur == round(6.0 * float(RATE))  # the talking is never re-timed


def test_a_reading_longer_than_the_footage_leaves_a_named_gap_never_a_silent_one(tmp_path):
    fake = recorded_project(tmp_path, {1: (0.0, 40.0)})  # a 40 s reading over a 30 s clip
    tl = build(fake, plan_for(1))
    cue = tl.voice[0]
    gap = next(e for e in tl.elements if isinstance(e, Black))
    assert gap.short_for == 1 and cue.short > 0
    assert cue.tl_dur == pytest.approx(40.0 * float(RATE), abs=1.0)  # the voice is whole all the same
    assert any("voiceover line 1 needs" in w and "is left as a gap" in w for w in tl.warnings)


# ---------------------------------------------------------------- real recordings, start to finish


def _samples():
    spec = importlib.util.spec_from_file_location("make_test_footage", ROOT / "samples" / "make_test_footage.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def record(out: Path, parts: list, tmp: Path) -> None:
    """A voice recording that says `parts` (text, or seconds of pause), with its true word times
    beside it for the sidecar transcriber."""
    samples = _samples()
    script = [("gap", 0.6)]
    for part in parts:
        script.append(("gap", float(part)) if isinstance(part, (int, float)) else ("say", part))
        if not isinstance(part, (int, float)):
            script.append(("gap", 0.5))
    wav, _dur, words, _segs = samples.talk_track(script, tmp, out.stem)
    out.parent.mkdir(parents=True, exist_ok=True)
    wav.replace(out)
    Path(str(out) + ".words.json").write_text(json.dumps({"words": words}))


def run(ws: Path, *args: str):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, list(args), catch_exceptions=False)
    finally:
        os.chdir(cwd)


L = {ln.number: ln.text for ln in voiceover.parse_script(SCRIPT)}
FOUR_AS_SAID = "The best tofu I ever had was like four hundred yen."
TALK = {"clip": "C002", "in": 1.0, "out": 8.9, "why": "on camera"}
PLAN = {
    "title": "Trip",
    "captions": "spoken",
    "items": [
        {"clip": "C003", "in": 0.3, "out": 3.6, "vo": 1, "why": "street", "section": "street"},
        {"clip": "C003", "in": 4.3, "out": 8.6, "vo": 2, "why": "street 2", "section": "street"},
        {"clip": "C003", "in": 11.8, "out": 15.2, "vo": 3, "why": "shutters", "section": "street"},
        TALK,
        {"clip": "C004", "in": 2.0, "out": 5.0, "vo": 4, "room": [0.5, 19.5], "why": "tofu", "section": "market"},
        {"clip": "C004", "in": 22.0, "out": 25.0, "vo": 5, "room": [20.5, 39.5], "why": "nobody", "section": "market"},
        {"clip": "C001", "in": 0.3, "out": 2.5, "vo": 6, "why": "after", "section": "market"},
    ],
}


def with_market_footage(footage: Path, out: Path) -> Path:
    """The sample clips plus C004: 40 s of wordless market footage, shot last. However slowly the
    test voice of this machine reads (`say` and espeak-ng differ by a third), there is footage for it."""
    for f in footage.iterdir():
        if f.is_file():
            shutil.copy2(f, out / f.name)
    subprocess.run(
        [
            *("ffmpeg", "-y", "-v", "error"),
            *("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30000/1001:d=40"),
            *("-f", "lavfi", "-i", "anoisesrc=d=40:c=pink:a=0.004"),
            *("-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p"),
            *("-c:a", "aac", "-ac", "2", "-metadata", "creation_time=2026-07-03T18:00:00Z"),
            str(out / "D_market.mp4"),
        ],
        check=True,
    )
    return out


@pytest.fixture(scope="module")
def trip(footage, tmp_path_factory):
    """Built once without a recording (v1); then recorded, matched and re-edited (v2)."""
    footage = with_market_footage(footage, tmp_path_factory.mktemp("trip_footage"))
    ws = tmp_path_factory.mktemp("ws")
    tmp = tmp_path_factory.mktemp("voice")
    assert run(ws, "init", ".").exit_code == 0
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    for cmd in (("new", "trip", str(footage)), ("ingest", "trip")):
        res = run(ws, *cmd)
        assert res.exit_code == 0, res.output
    root = ws / "projects" / "trip"
    (root / "analysis").mkdir(exist_ok=True)
    (root / "analysis" / "footage.md").write_text("notes")
    (root / "script.md").write_text(SCRIPT)
    (root / "storyboard.json").write_text(
        json.dumps(
            {
                "schema": "roughcut.storyboard/1",
                "story": "a street wakes up",
                "question": "is it really that quiet?",
                "beats": [
                    {"id": "street", "for": "the question", "carrier": "voiceover", "without_voiceover": "text"},
                    {"id": "market", "for": "the answer", "carrier": "voiceover", "without_voiceover": "talk"},
                ],
            }
        )
    )
    assert run(ws, "mode", "trip", "voiceover").exit_code == 0
    (root / "plan.json").write_text(json.dumps(PLAN))
    out = {}
    res = run(ws, "build", "trip", "--no-preview", "--no-reel")
    assert res.exit_code == 0, res.output
    out["status_v1"] = run(ws, "status", "trip").output

    # One long take: line 2 after a false start, 5 before 4, 4 in the reader's own words with an aside,
    # some chat that is in no line, and no line 6. Then a second file with line 2 again, slower.
    record(
        root / "voiceover" / "monday.wav",
        [
            L[1],
            "I walked it",
            1.0,
            L[2],
            L[3],
            1.5,
            "Hang on, is this thing still recording?",
            1.5,
            L[5],
            FOUR_AS_SAID + " Which is nothing.",
            1.0,
        ],
        tmp,
    )
    record(root / "voiceover" / "tuesday.wav", ["Okay.", 1.2, "I walked it twice,", 0.7, "before breakfast.", 0.8], tmp)
    os.utime(root / "voiceover" / "monday.wav", (1_800_000_000, 1_800_000_000))
    os.utime(root / "voiceover" / "tuesday.wav", (1_800_086_400, 1_800_086_400))
    out["status_added"] = run(ws, "status", "trip").output
    res = run(ws, "voiceover", "match", "trip")
    assert res.exit_code == 0, res.output
    out["match"] = res.output
    out["status_matched"] = run(ws, "status", "trip").output
    res = run(ws, "build", "trip", "--no-reel")
    assert res.exit_code == 0, res.output
    out["build"] = res.output
    out["status_v2"] = run(ws, "status", "trip").output
    return ws, root, out


def timeline(root: Path, version: str) -> dict:
    return json.loads((root / "out" / version / "timeline.json").read_text())


def test_the_stages_a_voiceover_project_goes_through(trip):
    _ws, _root, out = trip
    assert "stage: waiting for recording" in out["status_v1"]
    assert "voiceover/: 2 recordings, not matched yet" in out["status_added"]
    assert "stage: recording added (not matched yet)" in out["status_added"]
    assert out["status_added"].rstrip().endswith("next: roughcut voiceover match trip")
    assert "voiceover/: 2 recordings, 5 of 6 lines matched (1 worded differently, 1 missing)" in out["status_matched"]
    assert "stage: recording matched (not re-edited yet)" in out["status_matched"]
    assert "the matched recording has changed since" in out["status_matched"]
    assert "next: roughcut build trip" in out["status_matched"]
    assert "stage: re-edited" in out["status_v2"]


def test_the_match_lists_what_was_found_and_what_needs_a_look(trip):
    _ws, root, out = trip
    text = out["match"]
    assert "2 recordings, 6 lines: 4 as written, 1 worded differently, 0 uncertain, 1 missing" in text
    assert "Missing (not found in any recording):\n  6. I still think about that." in text
    assert (
        f"Worded differently (used as you said it):\n  4. {L[4]}\n     heard: “{FOUR_AS_SAID} Which is nothing.”"
        in text
    )
    assert "Ad-libs kept with their line:\n  4. “Which is nothing.”" in text
    assert "Retakes (the last complete one is used): line 2 ×2" in text
    assert "“Hang on, is this thing still recording?” (not in the script)" in text
    assert "I walked it”" not in text  # a false start is not worth a line of the summary
    assert "wrote projects/trip/takes.json" in text and "Next: roughcut build trip" in text
    assert "changes made in Resolve to an earlier one are not in it" in text
    takes = json.loads((root / "takes.json").read_text())
    assert takes["lines"]["2"]["file"] == "tuesday.wav" and takes["lines"]["1"]["file"] == "monday.wav"
    assert takes["lines"]["5"]["in"] < takes["lines"]["4"]["in"]  # read out of order, found all the same
    assert [u["why"] for u in takes["unused"]] == [
        "a false start of line 2",
        "an earlier take of line 2",
        "not in the script",
    ]
    assert all(f["lufs"] is not None for f in takes["files"])


def test_the_re_edit_follows_the_reading_and_warns_about_resolve(trip):
    _ws, root, out = trip
    assert "v2 is a new timeline. Anything you changed in Resolve on v1" in out["build"]
    v1, v2 = timeline(root, "v1"), timeline(root, "v2")
    takes = json.loads((root / "takes.json").read_text())["lines"]
    cues = {c["line"]: c for c in v2["voiceover"]}
    assert sorted(cues) == [1, 2, 3, 4, 5] and {c["state"] for c in cues.values()} == {"recorded"}
    for n, c in cues.items():
        assert c["dur"] == pytest.approx(takes[str(n)]["out"] - takes[str(n)]["in"], abs=0.04)  # not stretched
        assert c["file"] == takes[str(n)]["file"] and "no_picture" not in c
        under = [
            e for e in v2["elements"] if e["at"] < c["at"] + c["dur"] - 0.02 and c["at"] + 0.02 < e["at"] + e["dur"]
        ]
        assert under and all(e["item"] in c["items"] and "black" not in e for e in under)
    assert cues[4]["match"] == "changed"
    reserved = {c["line"]: c["dur"] for c in v1["voiceover"]}
    assert any(abs(reserved[n] - cues[n]["dur"]) > 0.2 for n in cues)  # the timing really moved

    def talk(t):
        return [(e["src_in"], e["src_out"], e["dur"]) for e in t["elements"] if e["item"] == 4]

    assert talk(v1) == talk(v2)  # the on-camera moment is intact
    assert not any(e["item"] == 7 for e in v2["elements"])  # the unread line's pictures are gone
    assert any("line 6 was not recorded: item 7 left out, the gap is closed" in n for n in v2["voiceover_notes"])
    report = (root / "out" / "v2" / "report.md").read_text()
    assert "**v2 is a new timeline." in report and "recorded, worded differently: “The best tofu I ever had" in report
    assert "`monday.wav` at 0:" in report and "Hang on, is this thing still recording?" in report
    assert (root / "out" / "v2" / "takes.json").read_bytes() == (root / "takes.json").read_bytes()


def test_the_voice_is_on_its_own_audio_lane_in_the_resolve_timeline(trip):
    _ws, root, _out = trip
    fcp = next((root / "out" / "v2").glob("*.fcpxml"))
    doc = read(fcp)
    v2 = timeline(root, "v2")
    voice = [p for p in doc["placed"] if p.lane == -2]
    assert [p.name for p in voice] == [f"voiceover · line {n}" for n in (1, 2, 3, 4, 5)]
    frame = doc["frame"]
    by_line = {c["line"]: c for c in v2["voiceover"]}
    for p, n in zip(voice, (1, 2, 3, 4, 5)):
        src = doc["assets"][p.ref].find("media-rep").get("src")
        assert src.endswith(f"/voiceover/{by_line[n]['file']}")
        assert doc["assets"][p.ref].get("start") == "0s" and doc["assets"][p.ref].get("hasVideo") is None
        assert (p.tl_start / frame).denominator == 1 and (p.duration / frame).denominator == 1
        assert float(p.tl_start) == pytest.approx(by_line[n]["at"], abs=0.001)
        assert float(p.src_in) == pytest.approx(by_line[n]["file_in"], abs=float(frame))
    xml = ET.parse(fcp).getroot()
    clips = [c for c in xml.iter("asset-clip") if c.get("lane") == "-2"]
    assert all(c.get("audioRole") == "dialogue" for c in clips)
    assert all(c.find("adjust-volume") is not None for c in clips)  # levelled
    # v1 had no recording: no voice lane at all.
    assert not [p for p in read(next((root / "out" / "v1").glob("*.fcpxml")))["placed"] if p.lane == -2]


def test_the_voice_is_heard_in_the_preview_and_camera_sound_is_lowered_under_it(trip):
    _ws, root, _out = trip
    v2 = timeline(root, "v2")
    preview = next((root / "out" / "v2").glob("*_preview.mp4"))

    def level(start: float, dur: float) -> float:
        err = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "info",
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{dur:.3f}",
                "-i",
                str(preview),
                "-af",
                "volumedetect",
                "-vn",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
        ).stderr
        return float(err.split("mean_volume:")[1].split("dB")[0])

    one = v2["voiceover"][0]
    assert level(one["at"] + 0.2, one["dur"] - 0.4) > -32  # a voice at the dialogue target
    xml = ET.parse(next((root / "out" / "v2").glob("*.fcpxml"))).getroot()
    street = next(c for c in xml.iter("asset-clip") if c.get("name", "").startswith("C003"))
    assert street.find("adjust-volume").get("amount") == "-15.0dB"


def test_captions_are_what_was_said(trip):
    _ws, root, _out = trip
    srt = next((root / "out" / "v2").glob("*.srt")).read_text()
    flat = " ".join(line for line in srt.splitlines() if line and not line[0].isdigit())
    assert "tofu I ever had" in flat and "Which is nothing" in flat
    assert "I still think about that" not in flat  # never read, so never captioned
    assert "Hang on" not in flat


def test_a_line_never_recorded_can_become_a_text_card(trip):
    ws, root, _out = trip
    plan = PLAN | {"voiceover": [{"line": 6, "use": "card", "card": "I still think about that."}]}
    res = run(ws, "check", "trip", "--plan", str(_write(root / "card-plan.json", plan)))
    assert res.exit_code == 0, res.output
    tl, _m, _e = __import__("roughcut.pipeline", fromlist=["check"]).check(_project(ws), root / "card-plan.json")
    assert [p.item for p in tl.pieces][-1] == 7
    assert [(o.text, o.card) for o in tl.overlays] == [("I still think about that.", 7)]


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data))
    return path


def _project(ws: Path):
    from roughcut.config import Workspace
    from roughcut.project import Project

    return Project.load(Workspace.load(ws), "trip")


def test_switching_modes_both_ways_loses_nothing(trip):
    """To no-voiceover and back: each mode has its own plan, and the script, the recordings and
    the takes stay exactly as they were."""
    ws, root, _out = trip
    kept = {p: p.read_bytes() for p in (root / "script.md", root / "takes.json", root / "voiceover" / "monday.wav")}
    with_voice = (root / "plan.json").read_bytes()

    res = run(ws, "mode", "trip", "no-voiceover")
    assert res.exit_code == 0, res.output
    assert not (root / "plan.json").exists() and (root / "plans" / "voiceover.json").read_bytes() == with_voice
    quiet = {
        "title": "Trip, no voice",
        "items": [TALK, {"card": "Nobody else was eating it."}, {"clip": "C003", "in": 4.3, "out": 8.6}],
    }
    (root / "plan.json").write_text(json.dumps(quiet))
    res = run(ws, "build", "trip", "--no-preview", "--no-reel")
    assert res.exit_code == 0, res.output
    latest = root / "out" / (root / "out" / "LATEST").read_text().strip()
    built = json.loads((latest / "timeline.json").read_text())
    assert built["voiceover"] == []
    assert [e.get("card") for e in built["elements"] if e.get("black")] == ["Nobody else was eating it."]
    assert not [p for p in read(next(latest.glob("*.fcpxml")))["placed"] if p.lane == -2]
    status = run(ws, "status", "trip").output
    assert "mode: no-voiceover (the voiceover plan is kept in plans/voiceover.json)" in status
    assert "stage: built" in status and "recording" not in status.split("stage:")[1].splitlines()[0]

    res = run(ws, "mode", "trip", "voiceover")
    assert res.exit_code == 0, res.output
    assert (root / "plan.json").read_bytes() == with_voice
    assert json.loads((root / "plans" / "no-voiceover.json").read_text()) == quiet
    assert all(p.read_bytes() == was for p, was in kept.items())
    assert mode.read(_project(ws)) == "voiceover"
    res = run(ws, "check", "trip")
    assert res.exit_code == 0, res.output
    status = run(ws, "status", "trip").output
    # Back where it was: the voiceover edit's own last build is the current one, with nothing to rebuild.
    assert "5 of 6 lines matched" in status, status
    assert "stage: re-edited" in status and "last build: v2 (voiceover)" in status, status
    assert (root / "out" / "LATEST").read_text().strip() == "v2"


# ---------------------------------------------------------------- what the build says about the voice


def test_a_voice_that_cannot_reach_the_target_is_said_not_hidden(tmp_path):
    """Both takes peaked near full level and sat 3 dB under the talking, while the report said
    "levelled to the dialogue target" and nothing was flagged."""
    from roughcut import pipeline

    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    takes = json.loads(recording.takes_path(fake.project).read_text())
    takes["files"][0] |= {"lufs": -18.6, "peak": -0.7}
    recording.takes_path(fake.project).write_text(json.dumps(takes))
    tl = build(fake, plan_for(1))
    line = tl.script[1]
    assert (line.gain_db, line.quiet_by) == (-0.3, pytest.approx(2.9))
    (note,) = [n for n in pipeline._recording_notes(fake.project, tl, {1}) if "your voice" in n]
    assert note.startswith("your voice stays under the talking on camera (take.wav by 2.9 dB): its loudest")
    assert "limiter on the voice track in Resolve" in note
    head = "\n".join(report.voiceover_lines(fake.project, tl))
    assert "about 2.9 dB under the dialogue target" in head and ", levelled to the dialogue target" not in head


def test_a_voice_with_room_is_levelled_and_nothing_is_flagged(tmp_path):
    from roughcut import pipeline

    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    takes = json.loads(recording.takes_path(fake.project).read_text())
    takes["files"][0] |= {"lufs": -20.0, "peak": -9.0}
    recording.takes_path(fake.project).write_text(json.dumps(takes))
    tl = build(fake, plan_for(1))
    assert (tl.script[1].gain_db, tl.script[1].quiet_by) == (4.0, 0.0)
    assert pipeline._recording_notes(fake.project, tl, {1}) == []
    assert ", levelled to the dialogue target" in "\n".join(report.voiceover_lines(fake.project, tl))


def test_check_says_what_happens_to_a_line_nobody_read(tmp_path):
    """After the match `check` printed OK and nothing else; the line and its picture went silently."""
    from roughcut import pipeline

    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    tl = build(fake, plan_for(1, 2))
    notes = pipeline._recording_notes(fake.project, tl, {1, 2})
    (note,) = [n for n in notes if "not recorded" in n]  # lines the plan has no pictures for are not its business
    assert note.startswith("voiceover line 2 was not recorded: it is left out with its pictures")
    assert '{"line": 2, "use": "card", "card": "…"}' in note
    table = "\n".join(report.voiceover_lines(fake.project, tl))
    assert "| 2 | | | | **not recorded: left out** |" in table
    assert "Line 2, 3, 4, 5, 6 not recorded, and left out; the rest is recorded: the pictures" in table
    assert "All recorded" not in table
    shown = voiceover.show(fake.project, tl.script, {1, 2}, 145)
    assert any("[not recorded: left out]" in ln for ln in shown)
    assert shown[-1].startswith("1 line recorded · 0:04.5 of voice") and "to record" not in shown[-1]


def test_a_line_shown_as_text_has_a_row_and_a_backing(tmp_path):
    """White text straight onto a bright picture was unreadable, and the report said "All recorded"
    without a word about the line."""
    fake = recorded_project(tmp_path, {1: (2.0, 6.5)})
    plan = {**plan_for(1, 2), "voiceover": [{"line": 2, "use": "card", "card": "It rained"}]}
    tl = build(fake, plan)
    (card,) = [o for o in tl.overlays if o.text == "It rained"]
    assert card.style == {"preset": "card", "bg": "#000000B3"}
    assert "| 2 | | | | shown as text: “It rained” |" in "\n".join(report.voiceover_lines(fake.project, tl))
