"""What a first try of the two-ways workflow on 150 clips tripped over: each point here was a place
where the tool said something misleading, or nothing."""

from __future__ import annotations

import json
import logging

import pytest
from click.testing import CliRunner
from PIL import Image

from roughcut import analyze, broll, pack, quality, report, storyboard
from roughcut.cli import main

from .conftest import words_from
from .test_storyboard import GOOD

PLAN = {"schema": "roughcut.plan/1", "title": "t", "items": []}


@pytest.fixture
def proj(fake):
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    fake.add("C002", 20.0, [])
    fake.project.root.mkdir(parents=True)
    return fake.project


# --- the storyboard list


def test_a_beat_of_whole_clips_is_not_given_a_length(proj):
    """The time after a beat was the sum of its whole clips, so a 4-minute plan read as 15 minutes."""
    out = storyboard.lines(storyboard.from_dict(GOOD, proj), proj)
    assert "C001 (whole clips: 0:10.0 to choose from)" in next(ln for ln in out if " arrival " in ln)


def test_a_beat_of_ranges_has_its_length_and_the_list_a_total(proj):
    beats = [
        {"id": "first", "for": "x", "clips": [{"clip": "C001", "in": 1.0, "out": 4.0}], "carrier": "talk"},
        {"id": "second", "for": "y", "clips": [{"clip": "C002", "in": 2.0, "out": 4.5}], "carrier": "music"},
        {"id": "third", "for": "z", "clips": ["C002"], "carrier": "music"},
    ]
    out = storyboard.lines(storyboard.from_dict({**GOOD, "beats": beats, "moments": []}, proj), proj)
    assert "C001 1–4 (0:03.0)" in next(ln for ln in out if " first " in ln)
    assert "ranges given add up to: 0:05.5; 1 beat more name whole clips" in out


def test_the_list_for_the_user_has_no_clip_ids_and_no_times(proj):
    out = storyboard.brief(storyboard.from_dict(GOOD, proj))
    text = "\n".join(out)
    assert out[0] == "Story: Three days in a city with no plan, told through what we ate."
    assert "The question it answers: Can you eat well without booking anything?" in out
    assert "Length: about 6:00\n" in text
    assert " 1. hook: why this trip, and the question (voiceover; without it: text on screen)" in out
    assert " 3. history: why the market exists (voiceover; left out without it)" in out
    assert "Built around: the first bite" in out
    assert "Decided without asking (say which to change):" in out
    assert "C001" not in text and "C002" not in text and "0:23" not in text


def test_the_list_for_the_user_follows_the_mode(proj):
    out = "\n".join(storyboard.brief(storyboard.from_dict(GOOD, proj), "no-voiceover"))
    assert "history" not in out and " 1. hook: why this trip, and the question (text on screen)" in out
    assert " 3. night:" in out  # numbered as they will play


def test_storyboard_brief_on_the_command_line(proj, monkeypatch):
    storyboard.path(proj).write_text(json.dumps(GOOD))
    monkeypatch.setattr("roughcut.cli._proj", lambda name, **kw: proj)
    res = CliRunner().invoke(main, ["storyboard", "t", "--brief"], catch_exceptions=False)
    assert res.exit_code == 0 and res.output.startswith("Story: Three days")
    assert "Next:" not in res.output and "C001" not in res.output
    full = CliRunner().invoke(main, ["storyboard", "t"], catch_exceptions=False).output
    assert "C001 1–4" in full and "Next: roughcut mode t voiceover" in full


# --- what the user answered is not an assumption


def test_confirmed_answers_are_kept_apart_from_assumptions(proj):
    sb = storyboard.from_dict({**GOOD, "confirmed": ["No music: you said so.", " "]}, proj)
    assert sb.confirmed == ["No music: you said so."]
    out = storyboard.lines(sb, proj)
    assert out.index("confirmed by the user:") < out.index("assumptions:")
    with pytest.raises(storyboard.StoryboardError) as e:
        storyboard.from_dict({**GOOD, "confirmed": "yes"}, proj)
    assert e.value.errors == ["storyboard.confirmed: a list of sentences"]


def test_the_report_says_what_the_user_told_it(proj):
    storyboard.path(proj).write_text(json.dumps({**GOOD, "confirmed": ["No music: you said so."]}))
    text = "\n".join(report.first_pass_lines(proj))
    assert "## What you told me\n\n- No music: you said so." in text
    assert text.index("## What you told me") < text.index("## Assumptions")
    assert "- No music" not in text.split("## Assumptions")[1]


# --- an opening called `hook`


def _repeat(section: str) -> dict:
    return {
        **PLAN,
        "items": [
            {"clip": "C002", "in": 2.0, "out": 5.0, "section": section},
            {"clip": "C002", "in": 2.0, "out": 5.0, "section": "market"},
        ],
    }


def test_a_hook_may_show_what_comes_later(fake, proj):
    """The storyboard example called the opening `hook`; only `teaser` was allowed to repeat."""
    for name in ("hook", "Hook", "teaser"):
        tl = fake.builder(_repeat(name)).build()
        assert not [w for w in tl.warnings if "already used" in w], name
    tl = fake.builder(_repeat("arrival")).build()
    assert [w for w in tl.warnings if "already used" in w and "allow_repeat" in w]


# --- dark clips


def dim(fake, clip: str, luma: float = 9.0) -> None:
    for sh in fake.analyses[clip].shots:
        sh.luma = luma


def test_check_names_an_item_that_is_too_dark_to_read(fake, proj):
    dim(fake, "C002")
    plan = {**PLAN, "items": [{"clip": "C001", "in": 0.5, "out": 4.0}, {"clip": "C002", "in": 2.0, "out": 5.0}]}
    tl = fake.builder(plan).build()
    warning = next(w for w in tl.warnings if "very dark" in w)
    assert "item 2 (C002 0.0–20.0, brightness 9)" in warning and "item 1" not in warning
    assert "lifting in Resolve" in warning


def test_a_bright_edit_has_no_dark_warning(fake, proj):
    tl = fake.builder({**PLAN, "items": [{"clip": "C002", "in": 2.0, "out": 5.0}]}).build()
    assert not [w for w in tl.warnings if "dark" in w]


@pytest.fixture
def scored(fake, proj, monkeypatch):
    fake.add("C003", 8.0, [])
    dim(fake, "C003")
    monkeypatch.setattr(broll, "load_analysis", lambda project, src: fake.analyses[src.id])
    monkeypatch.setattr(broll, "load_quality", lambda project, src: quality.empty())
    return fake


def test_the_dark_stretches_are_counted_apart(scored, proj):
    bright, dark = broll.usable(proj)
    assert [c.clip for c in dark] == ["C003"] and "C002" in [c.clip for c in bright]
    assert broll.too_dark(proj) == 1


def test_footage_md_says_how_much_b_roll_there_is(scored, proj):
    """ "Count what is usable first" had no number behind it."""
    (line,) = pack._broll_line(proj)
    bright, _ = broll.usable(proj)
    assert line.startswith(f"b-roll: 0:{sum(c.end - c.start for c in bright):04.1f} in {len(bright)} stretch")
    assert line.endswith("nobody talks over, and 1 more too dark to use")


def test_no_b_roll_line_for_a_project_with_none(fake, monkeypatch):
    fake.add("C001", 3.0, words_from([(0.1, 2.9, "talking")]))
    monkeypatch.setattr(broll, "load_analysis", lambda project, src: fake.analyses[src.id])
    monkeypatch.setattr(broll, "load_quality", lambda project, src: quality.empty())
    assert pack._broll_line(fake.project) == []


# --- contact sheets


def test_every_shot_has_its_mark_however_short(fake):
    """A 1 s shot after a 9 s one had no blue line: its only frame is its middle, and the old rule
    wanted a frame from its first half."""
    fake.add("C001", 10.0, [], cuts=[9.0])
    a = fake.analyses["C001"]
    times = pack.sample_times(a, 4.0)
    assert times == [2.25, 6.75, 9.5]
    assert pack.shot_marks(a, times) == {0, 2}


@pytest.fixture
def frames(monkeypatch):
    monkeypatch.setattr(pack.media, "grab_frames", lambda video, ts, w: [Image.new("RGB", (w, w * 9 // 16), "gray")])


def test_a_short_clips_sheet_is_as_wide_as_its_frames(fake, frames):
    """One-frame clips came on a six-frame canvas: 114 images that were five-sixths empty."""
    short = fake.add("C001", 3.0, [])
    long = fake.add("C002", 60.0, [])
    (fake.project.analysis_dir / "sheets").mkdir(parents=True)
    glance: dict = {}
    (one,) = pack.make_sheets(fake.project, short, fake.analyses["C001"], 4.0, glance)
    (many,) = pack.make_sheets(fake.project, long, fake.analyses["C002"], 4.0, glance)
    with Image.open(one) as a, Image.open(many) as b:
        assert a.width == 320 + 12 and b.width == 6 * 326 + 6
    assert [t for t, _ in glance["C001"]] == [1.5]
    assert [t for t, _ in glance["C002"]] == [2.0, 30.0, 58.0]


def _glance(n: int) -> dict:
    img = Image.new("RGB", (320, 180), "gray")
    return {f"C{i:03d}": [(0.5, img), (2.0, img), (3.5, img)] for i in range(1, n + 1)}


def test_the_overview_shows_every_clip_twenty_a_page(fake):
    for i in range(1, 46):
        fake.add(f"C{i:03d}", 4.0, [])
    folder = fake.project.analysis_dir
    folder.mkdir(parents=True)
    (folder / "overview_09.jpg").write_bytes(b"left from a bigger project")
    paths = pack.make_overview(fake.project, _glance(45), {"C001": "0:04.0 · no speech"})
    assert [p.name for p in paths] == ["overview_01.jpg", "overview_02.jpg", "overview_03.jpg"]
    assert not (folder / "overview_09.jpg").exists()
    with Image.open(paths[0]) as full, Image.open(paths[2]) as last:
        assert full.width == last.width and full.height > 3 * last.height  # 10 rows, then 3
        assert full.width < 1400  # six small frames across: readable when the page is scaled to fit


def test_one_clip_needs_no_overview(fake):
    fake.add("C001", 4.0, [])
    fake.project.analysis_dir.mkdir(parents=True)
    assert pack.make_overview(fake.project, _glance(1), {}) == []


# --- ingest


def test_word_time_corrections_go_to_the_log_not_the_terminal(fake, monkeypatch, caplog):
    """150 clips printed dozens of `held 0.7 s of silence` lines that nobody can act on."""
    src = fake.add("C001", 10.0, words_from([(0.0, 0.98, "Last")]))
    word = fake.analyses["C001"].words[0]
    monkeypatch.setattr(analyze.tr, "refit_words", lambda transcript, feat: [(word, 0.0, 1.68)])
    with caplog.at_level(logging.INFO, logger="roughcut"):
        analyze._refit(src, fake.analyses["C001"].transcript, fake.audio["C001"])
    (record,) = [r for r in caplog.records if "of silence" in r.getMessage()]
    assert getattr(record, "file_only", False) is True


# --- the length, before anyone is promised one


def _talk_and_pictures(fake):
    return fake.builder(
        {
            **PLAN,
            "items": [
                {"clip": "C001", "in": 0.5, "out": 4.0, "section": "arrival"},
                {"clip": "C002", "in": 2.0, "out": 8.0, "section": "night"},
            ],
        }
    ).build()


def test_check_says_where_the_time_goes(fake, proj):
    """A 4:30 storyboard built to 6:53 and nothing said so: the target was never compared."""
    tl = _talk_and_pictures(fake)
    out = storyboard.length_lines(tl, None)
    assert out[0].startswith("  talking 0:0") and "· pictures and black 0:06.0" in out[0]
    assert out[1].startswith("  by section: arrival 0:0") and "· night 0:06.0" in out[1]
    assert len(out) == 2


def test_check_compares_the_length_with_the_one_the_storyboard_asks_for(fake, proj):
    tl = _talk_and_pictures(fake)
    over = "\n".join(storyboard.length_lines(tl, 1.0))
    assert (
        "! the storyboard asks for 0:01.0: this is 0:06." in over and " over. Cut, or offer the honest length" in over
    )
    short = "\n".join(storyboard.length_lines(tl, 60.0))
    assert (
        "! the storyboard asks for 1:00.0: this is 0:5" in short
        and " short. Put back what was cut for length, or offer" in short
    )
    assert "  ✓ the storyboard asks for 0:09.5" in storyboard.length_lines(tl, 9.5)  # within a few seconds


def test_the_check_command_prints_it(fake, proj, monkeypatch):
    storyboard.path(proj).write_text(json.dumps({**GOOD, "target_length": 1}))
    proj.plan_file.write_text("{}")
    monkeypatch.setattr("roughcut.cli._proj", lambda name, **kw: proj)
    monkeypatch.setattr("roughcut.pipeline.check", lambda p, plan=None: (_talk_and_pictures(fake), {}, {"targets": {}}))
    out = CliRunner().invoke(main, ["check", "t"], catch_exceptions=False).output
    assert out.startswith("OK: 0:07.") and "\n  ! the storyboard asks for 0:01.0" in out and "by section:" in out


def test_check_says_it_held_the_plan_against_the_storyboard(proj):
    """With every beat covered `check` said nothing, which also is what it says when it never looked."""
    sb = storyboard.from_dict({**GOOD, "beats": [{**b, "note": "needs explaining"} for b in GOOD["beats"]]}, proj)
    sections = ["hook", "arrival", "Arrival", "night", ""]
    assert storyboard.cover_lines(sb, sections, "voiceover") == ["  storyboard: 3 of 4 beats have items"]
    assert storyboard.cover_lines(sb, sections, "no-voiceover") == [
        "  storyboard: 3 of 3 beats have items; not in this edit: history (needs explaining)"
    ]
    assert storyboard.cover_lines(sb, ["somewhere"], None) == []
    assert "note: needs explaining" in next(ln for ln in storyboard.lines(sb, proj) if " history " in ln)


# --- notes that nothing in the plan can clear


def test_the_note_about_markers_is_not_counted_as_a_warning(fake, proj, monkeypatch):
    """`status` said `1 warning(s)` on every healthy project, and a real one would hide behind it."""
    from roughcut import media, pipeline, resolve, status

    plan = {**PLAN, "items": [{"clip": "C002", "in": 2.0, "out": 5.0}], "markers": [{"at": {"tl": 1.0}, "note": "MAP"}]}
    tl = fake.builder(plan).build()
    tl.warnings += resolve.warnings(tl)
    (standing,) = [w for w in tl.warnings if resolve.is_standing(w)]
    assert "this note will not be on the timeline" in standing
    proj.plan_file.write_text(json.dumps(plan))
    monkeypatch.setattr(pipeline, "check", lambda p, plan=None: (tl, {}, {"targets": {}}))
    monkeypatch.setattr(media, "discover", lambda paths, skip=(): [])
    assert any(ln.startswith("plan.json: 0:03.0, 1 shots, 0 warning(s)") for ln in status.lines(proj))
    monkeypatch.setattr("roughcut.cli._proj", lambda name, **kw: proj)
    out = CliRunner().invoke(main, ["check", "t"], catch_exceptions=False).output
    assert "\n  · Resolve does not show markers" in out and "  ! Resolve" not in out


def test_the_repeat_warning_names_the_sections_that_may_repeat(fake, proj):
    tl = fake.builder(_repeat("arrival")).build()
    (w,) = [w for w in tl.warnings if "already used" in w]
    assert "a section named teaser, hook, intro or preview" in w


# --- the build says when only the dressing changed


def _version(root, name: str, elements: list) -> object:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "timeline.json").write_text(json.dumps({"elements": elements, "labels": [name]}))
    return folder


def test_a_build_with_the_same_pictures_says_so(tmp_path):
    """Three labels moved, and nine cut sheets to look through again to find that nothing had."""
    from roughcut.cli import _same_cut_as

    cut = [{"item": 1, "at": 0.0, "dur": 2.0}, {"item": 2, "at": 2.0, "dur": 3.0}]
    v1 = _version(tmp_path, "v1", cut)
    assert _same_cut_as(v1) == ""
    assert _same_cut_as(_version(tmp_path, "v2", cut)) == "v1"
    assert _same_cut_as(_version(tmp_path, "v3", [*cut[:1], {"item": 2, "at": 2.0, "dur": 3.5}])) == ""
    assert _same_cut_as(_version(tmp_path, "v10", cut)) == ""  # held against v3, the one before it


def test_a_report_without_a_reel_does_not_send_anyone_to_it():
    import inspect

    text = inspect.getsource(report.write_report)
    assert 'if outputs.get("reel")' in text and "No left-out reel was made for this build" in text
