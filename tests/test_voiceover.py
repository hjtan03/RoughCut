"""script.md, the time kept for each line, the recording page, and where a voiceover project stands."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import mode, pipeline, status, voiceover
from roughcut.analyze import ANALYSIS_VERSION, SourceCache
from roughcut.build import BuildError
from roughcut.cli import main
from roughcut.config import Settings
from roughcut.plan import Plan, PlanError
from roughcut.voiceover import ScriptError, VoiceLine, parse_script, reserve_seconds, spoken_words

from .test_storyboard import GOOD

SCRIPT = """# Voiceover script: trip

<!-- Change the words as much as you like.
     3. this is a comment, not a line -->

## arrival

1. I landed with no plan and one address.
2. The address was wrong.
   It had been wrong for three years.

> a note to self: slow down here

## market

4) The best tofu ever cost [BLANK: how much?].

Some loose thought that is not a line.

7. Nobody else was eating it.
"""


# ---------------------------------------------------------------- the script


def test_numbered_lines_are_read_with_their_beat_and_everything_else_is_left_alone():
    lines = parse_script(SCRIPT)
    assert [(ln.number, ln.beat) for ln in lines] == [(1, "arrival"), (2, "arrival"), (4, "market"), (7, "market")]
    assert lines[1].text == "The address was wrong. It had been wrong for three years."  # a line may run on
    assert lines[2].text == "The best tofu ever cost [BLANK: how much?]."
    assert lines[2].blanks == ["[BLANK: how much?]"] and lines[2].spoken == "The best tofu ever cost ."
    assert lines[3].text == "Nobody else was eating it."


def test_the_same_number_twice_is_an_error_that_names_it():
    with pytest.raises(ScriptError, match="line 2 is there twice"):
        parse_script("1. one\n2. two\n2. two again\n")


def test_an_empty_script_has_no_lines():
    assert parse_script("# nothing yet\n\nJust thinking.\n") == []


@pytest.mark.parametrize(
    "text, words",
    [
        ("I landed with no plan and one address.", 8),
        ("It cost ¥1,200.", 2 + 1 + 0.7 * 4),  # a number is said as several words
        ("Wait — what?", 2),  # a dash is not a word
        ("The best tofu ever cost [BLANK: how much?].", 5),
    ],
)
def test_words_as_spoken(text, words):
    assert spoken_words(text) == pytest.approx(words)


def test_time_is_kept_at_the_reading_speed_with_a_second_for_each_blank():
    assert reserve_seconds("one two three four five six seven eight nine ten " * 3, 145) == pytest.approx(
        30 / 145 * 60, abs=0.001
    )
    assert reserve_seconds("The best tofu ever cost ____.", 145) == pytest.approx(5 / 145 * 60 + 1.0, abs=0.001)
    assert reserve_seconds("No.", 145) == 0.8  # never less than a breath
    assert reserve_seconds("one two three four five", 120) > reserve_seconds("one two three four five", 160)


def test_words_are_spread_over_a_line_by_their_length():
    spread = voiceover.spread_words("I [BLANK: what?] extraordinarily", 4.0)
    assert [w for _, _, w in spread] == ["I", "extraordinarily"]
    assert spread[0][0] == 0 and spread[-1][1] == pytest.approx(4.0)
    assert spread[1][1] - spread[1][0] > 5 * (spread[0][1] - spread[0][0])


# ---------------------------------------------------------------- plan.json


def plan_of(**item) -> dict:
    return {"items": [{"clip": "C001", "in": 2.0, "out": 5.0, **item}]}


def test_vo_takes_a_line_number_or_a_list():
    assert Plan.from_dict(plan_of(vo=3)).items[0].vo == (3,)
    assert Plan.from_dict(plan_of(vo=[3, 4])).items[0].vo == (3, 4)
    assert Plan.from_dict(plan_of()).items[0].vo == ()
    plan = Plan.from_dict(
        {"items": [plan_of(vo=[4, 3])["items"][0], plan_of(vo=3)["items"][0], plan_of(vo=9)["items"][0]]}
    )
    assert plan.voice_lines == [4, 3, 9]


@pytest.mark.parametrize(
    "item, says",
    [
        ({"vo": "three"}, "items[1].vo: a line number of script.md"),
        ({"vo": 0}, "items[1].vo: a line number of script.md"),
        ({"vo": []}, "items[1].vo: a line number of script.md"),
        ({"vo": [3, 3]}, "items[1].vo: a line is listed twice"),
        ({"vo": 3, "room": [4, 3]}, "items[1].room: [from, to] in source seconds"),
        ({"vo": 3, "room": [3, 4]}, "items[1].room: [3, 4] must contain the item's own in and out"),
    ],
)
def test_bad_vo_and_room_are_named(item, says):
    with pytest.raises(PlanError) as e:
        Plan.from_dict(plan_of(**item))
    assert any(says in x for x in e.value.errors), e.value.errors


def test_line_options():
    plan = Plan.from_dict(
        {
            **plan_of(vo=3),
            "voiceover": [
                {"line": 3, "tone": "dry"},
                {"line": 7, "use": "card", "card": "¥1,200. For this."},
                {"line": 9, "use": "skip", "gap": 1.5},
            ],
        }
    )
    assert plan.voiceover[3].tone == "dry" and plan.voiceover[3].use == "voice"
    assert (plan.voiceover[7].use, plan.voiceover[7].card) == ("card", "¥1,200. For this.")
    assert (plan.voiceover[9].use, plan.voiceover[9].gap) == ("skip", 1.5)


@pytest.mark.parametrize(
    "option, says",
    [
        ({"line": "x"}, "voiceover[1].line: the number of a line in script.md"),
        ({"line": 3, "use": "sing"}, "voiceover[1].use: one of voice, card, skip"),
        ({"line": 3, "use": "card"}, "voiceover[1].card: the short text to show"),
        ({"line": 3, "gap": -1}, "voiceover[1].gap: seconds of pause"),
        ({"line": 3, "speed": 2}, "voiceover[1]"),
    ],
)
def test_bad_line_options_are_named(option, says):
    with pytest.raises(PlanError) as e:
        Plan.from_dict({**plan_of(vo=3), "voiceover": [option]})
    assert any(says in x for x in e.value.errors), e.value.errors


def test_a_line_listed_twice_in_the_options_is_an_error():
    with pytest.raises(PlanError, match="line 3 is listed twice"):
        Plan.from_dict({**plan_of(vo=3), "voiceover": [{"line": 3}, {"line": 3}]})


def test_music_knows_whether_the_plan_gave_its_level():
    plan = Plan.from_dict(
        {**plan_of(), "music": [{"file": "a", "from": {"item": 1}}, {"file": "a", "from": {"item": 1}, "gain_db": -18}]}
    )
    assert [m.gain_set for m in plan.music] == [False, True]


# ---------------------------------------------------------------- the lines the build gets


def with_script(fake, text=SCRIPT):
    fake.project.root.mkdir(parents=True, exist_ok=True)
    voiceover.script_path(fake.project).write_text(text)
    return fake.project


def test_lines_for_takes_words_from_the_script_and_use_from_the_plan(fake):
    proj = with_script(fake)
    plan = Plan.from_dict(
        {
            **plan_of(vo=[1, 2]),
            "voiceover": [
                {"line": 2, "tone": "flat"},
                {"line": 4, "use": "card", "card": "¥1,200"},
                {"line": 7, "use": "skip"},
            ],
        }
    )
    lines = voiceover.lines_for(proj, plan, Settings())
    assert list(lines) == [1, 2, 4, 7]
    assert lines[1].seconds == reserve_seconds("I landed with no plan and one address.", 145)
    assert (lines[2].tone, lines[2].beat, lines[2].state) == ("flat", "arrival", "reserved")
    assert lines[4].use == "card" and lines[4].seconds == pytest.approx(1.0 + 0.3 * 1, abs=1.0)  # time to read the card
    assert lines[7].use == "skip"


def test_a_plan_without_voiceover_needs_no_script(fake):
    assert voiceover.lines_for(fake.project, Plan.from_dict(plan_of()), Settings()) is None


def test_vo_without_a_script_says_so(fake):
    fake.project.root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ScriptError, match="has no script.md"):
        voiceover.lines_for(fake.project, Plan.from_dict(plan_of(vo=1)), Settings())


def test_the_users_edit_of_the_script_is_what_the_next_check_uses(fake):
    """The words live in script.md alone: change a line there and its pictures follow."""
    fake.add("C001", 30.0, [])
    proj = with_script(fake, "1. Short.\n")
    plan = {"items": [{"clip": "C001", "in": 2.0, "out": 5.0, "vo": 1}]}

    def frames() -> int:
        b = fake.builder(plan)
        b.voice = voiceover.lines_for(proj, b.plan, b.s)
        return b.build().total_frames

    before = frames()
    voiceover.script_path(proj).write_text(
        "1. Not short at all, in fact I went on about it for quite a while longer.\n"
    )
    assert frames() > before + 60


# ---------------------------------------------------------------- show


def lines_of(text=SCRIPT, **use) -> dict[int, VoiceLine]:
    out = {}
    for ln in parse_script(text):
        out[ln.number] = VoiceLine(ln.number, ln.text, reserve_seconds(ln.text, 145), beat=ln.beat, blanks=ln.blanks)
        if ln.number in use.get("skip", ()):
            out[ln.number].use = "skip"
    return out


def test_show_lists_lines_seconds_and_what_is_open(fake):
    text = voiceover.show(fake.project, lines_of(skip=(7,)), {1, 2}, 145)
    joined = "\n".join(text)
    assert "arrival" in text and "market" in text
    assert "  1.  3.3 s  I landed with no plan and one address." in text
    assert "[no pictures in plan.json; 1 blank to fill in]" in joined
    assert "7.  2.1 s  Nobody else was eating it.   [skipped]" in joined
    assert text[-1] == "3 lines to record · 0:10.9 of voice at 145 words a minute · 1 blank to fill in"


# ---------------------------------------------------------------- the recording page


def test_the_page_is_one_file_with_every_line_its_seconds_tone_and_a_script_only_view():
    lines = lines_of()
    lines[2].tone = "flat, <deadpan>"
    lines[7].use, lines[7].card = "card", "nobody else"
    jpeg = b"\xff\xd8fake"
    page = voiceover.page(
        "Tokyo & back", "tokyo", lines, {1: [jpeg, jpeg]}, {"arrival": (1, "set the question")}, 145, "abc123", "today"
    )
    assert page.startswith("<!DOCTYPE html>")
    assert "<title>Tokyo &amp; back: voiceover</title>" in page
    # Self-contained: no file, script or style is fetched.
    assert "http" not in page and "<script" not in page and 'src="data:image/jpeg;base64,' in page
    assert page.count("<img") == 2
    assert "Beat 1 · arrival" in page and "set the question" in page and ">market<" in page
    assert '<div class="n">2</div>' in page and "It had been wrong for three years." in page
    assert "<b>3.3 s</b>" in page and "flat, &lt;deadpan&gt;" in page
    assert '<span class="blank">[BLANK: how much?]</span>' in page and "fill in the marked blank" in page
    assert 'class="line off" id="line-7"' in page and "shown as text, “nobody else”" in page
    assert "3 lines · about 0:10.9 of voice" in page
    assert 'id="plain"' in page and "Show the script only" in page and "@media print" in page
    assert "projects/tokyo/voiceover/" in page and "roughcut voiceover page tokyo" in page
    assert '<meta name="roughcut-script" content="abc123">' in page


def test_writing_the_page_makes_the_folder_it_asks_for(fake, tmp_path):
    """The user was told three times to put audio in voiceover/, a folder that did not exist."""
    proj = with_script(fake)
    voiceover.write_page(proj, None, lines_of(), 145)
    assert (proj.root / "voiceover").is_dir() and not list((proj.root / "voiceover").iterdir())
    # Theirs already, even as a link to where they keep recordings: left exactly as it is.
    (proj.root / "voiceover").rmdir()
    elsewhere = tmp_path / "recordings"
    elsewhere.mkdir()
    (elsewhere / "take.m4a").write_bytes(b"x")
    (proj.root / "voiceover").symlink_to(elsewhere)
    voiceover.write_page(proj, None, lines_of(), 145)
    assert (proj.root / "voiceover").is_symlink() and (elsewhere / "take.m4a").read_bytes() == b"x"


def test_the_page_knows_which_script_it_was_made_from(fake):
    proj = with_script(fake)
    assert voiceover.page_stamp(proj.root / voiceover.PAGE_NAME) is None
    out = voiceover.write_page(proj, None, lines_of(), 145)
    assert out == proj.root / "recording-page.html"
    assert voiceover.page_stamp(out) == voiceover.stamp(proj)
    voiceover.script_path(proj).write_text(SCRIPT + "\n8. One more thing.\n")
    assert voiceover.page_stamp(out) != voiceover.stamp(proj)


# ---------------------------------------------------------------- the commands


def run(ws: Path, *args: str):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, list(args), catch_exceptions=False)
    finally:
        os.chdir(cwd)


def test_show_and_page_work_from_the_script_alone(ready):
    proj = with_script(ready)
    ws = proj.workspace.root
    (ws / "roughcut.toml").write_text("")
    proj.save()
    res = run(ws, "voiceover", "show", proj.name)
    assert res.exit_code == 0 and "4 lines to record" in res.output and "no pictures" not in res.output
    res = run(ws, "voiceover", "page", proj.name)
    assert res.exit_code == 0 and f"wrote projects/{proj.name}/recording-page.html" in res.output
    assert "no pictures on it yet" in res.output
    voiceover.script_path(proj).unlink()
    res = run(ws, "voiceover", "show", proj.name)
    assert res.exit_code != 0 and "has no script.md yet" in res.output


def test_a_broken_script_is_one_clear_error(ready):
    proj = with_script(ready, "1. one\n1. one again\n")
    ws = proj.workspace.root
    (ws / "roughcut.toml").write_text("")
    proj.save()
    res = run(ws, "voiceover", "show", proj.name)
    assert res.exit_code != 0 and "script.md has problems" in res.output and "line 1 is there twice" in res.output


# ---------------------------------------------------------------- status


def said(fake) -> tuple[str, str]:
    lines = status.lines(fake.project)
    return "\n".join(lines), lines[-1]


def first_pass(ready, monkeypatch, script=SCRIPT, plan=True):
    proj = ready.project
    extra = ready.add("C002", 30.0, [])
    extra.missing = extra.changed = False
    meta = SourceCache(proj, extra).p("analysis.json")
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"version": ANALYSIS_VERSION}))
    (proj.root / "storyboard.json").write_text(
        json.dumps(
            {
                **GOOD,
                "moments": [],
                "beats": [
                    {"id": "arrival", "for": "set the question", "carrier": "voiceover", "without_voiceover": "text"}
                ],
            }
        )
    )
    mode.switch(proj, "voiceover")
    if script:
        with_script(ready, script)
    if plan:
        proj.plan_file.write_text(
            json.dumps(
                {
                    "items": [
                        {"clip": "C002", "in": 2.0, "out": 5.0, "vo": [1, 2], "section": "arrival"},
                        {"clip": "C002", "in": 12.0, "out": 15.0, "vo": [4, 7], "section": "arrival"},
                    ]
                }
            )
        )

    def check(p):
        b = ready.builder(json.loads(p.plan_file.read_text()))
        b.voice = voiceover.lines_for(p, b.plan, b.s)
        return b.build(), {}, {}

    monkeypatch.setattr(pipeline, "check", check)
    return proj


def fake_build(proj, recorded=False, again=False) -> Path:
    out = proj.out_dir / "v1"
    out.mkdir(parents=True, exist_ok=again)
    shutil.copy2(proj.plan_file, out / "plan.json")
    shutil.copy2(voiceover.script_path(proj), out / "script.md")
    cues = [{"line": n, "state": "recorded" if recorded else "reserved"} for n in (1, 2, 4, 7)]
    (out / "timeline.json").write_text(json.dumps({"voiceover": cues}))
    (proj.out_dir / "LATEST").write_text("v1\n")
    return out


def test_status_asks_for_the_script_first(ready, monkeypatch):
    first_pass(ready, monkeypatch, script="", plan=False)
    text, todo = said(ready)
    assert "script.md: none yet" in text
    assert "at most 8 short questions" in todo and "write script.md" in todo


def test_status_sums_up_the_script_and_waits_for_the_recording(ready, monkeypatch):
    proj = first_pass(ready, monkeypatch)
    text, todo = said(ready)
    assert "script.md: 4 lines, about 0:13.0 at 145 words a minute, 1 blank to fill in" in text
    assert "stage: first pass (plan written, not built yet)" in text and todo == f"next: roughcut build {proj.name}"
    fake_build(proj)
    text, todo = said(ready)
    assert "stage: waiting for recording" in text
    record = (
        f"record the lines on projects/{proj.name}/recording-page.html and put the recording in "
        f"projects/{proj.name}/voiceover/"
    )
    # The blank comes first: `next` is the line a session acts on, and it went straight to recording.
    assert todo == f"next: fill in the blank in script.md (line 4), then {record}"
    script = voiceover.script_path(proj)
    script.write_text(script.read_text().replace("[BLANK: how much?]", "two hundred yen"))
    fake_build(proj, again=True)
    assert said(ready)[1] == f"next: {record}"


def test_changing_the_script_makes_the_build_old(ready, monkeypatch):
    proj = first_pass(ready, monkeypatch)
    fake_build(proj)
    voiceover.write_page(proj, None, lines_of(), 145)
    assert "older than script.md" not in said(ready)[0]
    voiceover.script_path(proj).write_text(SCRIPT.replace("one address", "one wrong address"))
    text, todo = said(ready)
    assert "script.md has changed since" in text and todo == f"next: roughcut build {proj.name}"
    assert f"recording-page.html is older than script.md: roughcut voiceover page {proj.name}" in text


def test_a_build_with_every_line_recorded_is_not_waiting(ready, monkeypatch):
    proj = first_pass(ready, monkeypatch)
    fake_build(proj, recorded=True)
    assert "stage: built" in said(ready)[0]


def test_no_voiceover_mode_never_waits_for_a_recording(ready, monkeypatch):
    proj = first_pass(ready, monkeypatch)
    fake_build(proj)
    mode.switch(proj, "no-voiceover")
    text, _ = said(ready)
    assert "waiting for recording" not in text and "script.md:" not in text


def test_a_script_problem_stops_the_check_with_the_files_name(fake):
    fake.add("C001", 30.0, [])
    proj = with_script(fake, "1. one\n1. again\n")
    proj.plan_file.write_text(json.dumps(plan_of(vo=1)))
    with pytest.raises(BuildError, match="script.md: line 1 is there twice"):
        pipeline.check(proj)


# ---------------------------------------------------------------- end to end, on real files


@pytest.fixture(scope="module")
def spoken(footage, tmp_path_factory):
    """A project with a script and a plan in voiceover mode, built with the scratch voice."""
    if voiceover.speaker() is None:
        pytest.skip("needs macOS `say` or espeak-ng")
    ws = tmp_path_factory.mktemp("ws")
    assert run(ws, "init", ".").exit_code == 0
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    for cmd in (("new", "trip", str(footage)), ("ingest", "trip")):
        res = run(ws, *cmd)
        assert res.exit_code == 0, res.output
    root = ws / "projects" / "trip"
    (root / "script.md").write_text(
        "## street\n\n1. Nobody tells you how quiet this street is.\n2. I walked it twice [BLANK: why?].\n\n"
        "## after\n\n3. Then it rained.\n"
    )
    plan = {
        "title": "Trip",
        "captions": "spoken",
        "items": [
            {"clip": "C001", "in": 0.4, "out": 3.1, "why": "arrival"},
            {"clip": "C003", "in": 0.3, "out": 1.8, "vo": [1, 2], "why": "street", "section": "street"},
            {"clip": "C002", "in": 1.0, "out": 8.9, "why": "intro"},
            {"clip": "C003", "in": 2.2, "out": 3.0, "vo": 3, "why": "street again", "section": "after"},
        ],
        "voiceover": [{"line": 1, "tone": "quiet, a little amazed"}],
    }
    (root / "plan.json").write_text(json.dumps(plan))
    res = run(ws, "build", "trip", "--scratch-voice", "--no-reel")
    assert res.exit_code == 0, res.output
    return ws, root, res.output


def test_the_build_times_the_pictures_and_says_what_was_made(spoken):
    ws, root, output = spoken
    assert "recording page: projects/trip/recording-page.html" in output
    st = json.loads((root / "out" / "v1" / "timeline.json").read_text())
    cues = st["voiceover"]
    assert [c["line"] for c in cues] == [1, 2, 3] and {c["state"] for c in cues} == {"reserved"}
    for c in cues:
        under = [
            e for e in st["elements"] if e["at"] < c["at"] + c["dur"] - 0.02 and c["at"] + 0.02 < e["at"] + e["dur"]
        ]
        assert under and all(e["item"] in c["items"] for e in under)
    assert (root / "out" / "v1" / "script.md").read_text() == (root / "script.md").read_text()
    report = (root / "out" / "v1" / "report.md").read_text()
    assert "## Voiceover" in report and "None recorded yet" in report and "computer reading" in report
    assert "script line 2 still has a blank to fill in" in report
    assert (root / "voiceover").is_dir()  # where the recording goes


def test_the_scratch_voice_is_heard_in_the_preview(spoken):
    ws, root, _ = spoken
    st = json.loads((root / "out" / "v1" / "timeline.json").read_text())
    preview = next((root / "out" / "v1").glob("*_preview.mp4"))
    first = st["voiceover"][0]

    def level(start: float, dur: float) -> float:
        out = subprocess.run(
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
        return float(out.split("mean_volume:")[1].split("dB")[0])

    # C003 is muted street footage in the test set: with its sound lowered, what is left is the voice.
    assert level(first["at"] + 0.3, first["dur"] - 0.6) > -40


def test_the_scratch_voice_is_never_in_the_resolve_timeline(spoken):
    ws, root, _ = spoken
    fcp = next((root / "out" / "v1").glob("*.fcpxml"))
    sources = [rep.get("src", "") for rep in ET.parse(fcp).getroot().iter("media-rep")]
    assert sources and not any("scratch_voice" in src or src.endswith(".wav") for src in sources), sources
    assert list(ws.rglob("scratch_voice/*.wav"))  # the readings exist: in the cache, and only there


def test_the_recording_page_has_pictures_of_what_each_line_plays_over(spoken):
    ws, root, _ = spoken
    page = (root / "recording-page.html").read_text()
    assert page.count("data:image/jpeg;base64,") >= 2
    assert "Nobody tells you how quiet this street is." in page and "quiet, a little amazed" in page
    made_from = hashlib.sha1((root / "script.md").read_bytes()).hexdigest()[:12]
    assert voiceover.page_stamp(root / "recording-page.html") == made_from


def test_status_after_the_first_build(spoken):
    ws, root, _ = spoken
    (root / "storyboard.json").write_text(
        json.dumps(
            {
                "schema": "roughcut.storyboard/1",
                "story": "a street",
                "question": "is it really that quiet?",
                "beats": [
                    {"id": "street", "for": "the question", "carrier": "voiceover", "without_voiceover": "text"},
                    {"id": "after", "for": "the answer", "carrier": "voiceover", "without_voiceover": "drop"},
                ],
            }
        )
    )
    assert run(ws, "mode", "trip", "voiceover").exit_code == 0
    (root / "analysis").mkdir(exist_ok=True)
    (root / "analysis" / "footage.md").write_text("notes")
    out = run(ws, "status", "trip").output
    assert "stage: waiting for recording" in out, out
    assert "next: fill in the blank in script.md (line 2), then record the lines on projects/trip/recording-page" in out
