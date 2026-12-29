"""`roughcut eval`: labels read from an exported FCPXML, scored against whole-clip tightening."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import evaluate
from roughcut.config import Settings

from .conftest import FakeProject, words_from

FPS = Fraction(30000, 1001)
FRAME = float(1 / FPS)

# Talking with an "um" (2.6–3.0), a long pause (5.0–7.0) and a short breath that must stay (8.5–8.8).
WORDS = [
    (1.0, 1.4, "so"),
    (1.5, 2.0, "today"),
    (2.6, 3.0, "um"),
    (3.6, 4.0, "we"),
    (4.1, 5.0, "walked"),
    (7.0, 7.5, "to"),
    (7.6, 8.5, "Shibuya"),
    (8.8, 9.3, "and"),
    (9.4, 10.0, "ate"),
]


@pytest.fixture
def proj(tmp_path, monkeypatch):
    fake = FakeProject(tmp_path)
    fake.add("C001", 12.0, words_from(WORDS))
    fake.add("C002", 8.0, words_from([(1.0, 1.5, "hello"), (1.6, 2.2, "there")]))
    real = evaluate.Builder

    def builder(project, plan):
        b = real(project, plan)
        b._analysis, b._audio = fake.analyses, fake.audio
        return b

    monkeypatch.setattr(evaluate, "Builder", builder)
    return fake


def fcp(seconds: float) -> str:
    """A frame-aligned FCPXML time."""
    frames = round(seconds / FRAME)
    return f"{frames * 1001}/30000s"


def labels_file(
    path: Path,
    markers: list[tuple[str, float, float, str]],
    *,
    tc: float = 3600.0,
    clip_in: float = 0.0,
    tc_start: float = 3600.0,
    body: str | None = None,
    src: str = "/x/C001.mov",
    extra: str = "",
) -> Path:
    """What Resolve exports: the asset and the sequence both start at 01:00:00:00, markers sit on the
    clip in the asset's own time. `markers`: (clip, source seconds, duration seconds, name)."""

    def mk(seconds, dur, name):
        return f'<marker start="{fcp(tc + seconds)}" duration="{fcp(dur) if dur else "1001/30000s"}" value="{name}"/>'

    if body is None:
        body = (
            f'<asset-clip ref="r2" name="C001" offset="{fcp(tc_start)}" start="{fcp(tc + clip_in)}" '
            f'duration="{fcp(12.0 - clip_in)}" format="r1" tcFormat="NDF">'
            + "".join(mk(s, d, n) for c, s, d, n in markers if c == "C001")
            + "</asset-clip>"
        )
    path.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
 <resources>
  <format id="r1" frameDuration="1001/30000s" width="1920" height="1080"/>
  <asset id="r2" name="C001.mov" start="{fcp(tc)}" duration="{fcp(12.0)}" hasVideo="1" format="r1" hasAudio="1">
   <media-rep kind="original-media" src="file://{src.replace(" ", "%20")}"/>
  </asset>
  {extra}
 </resources>
 <library><event name="Timeline 1"><project name="Timeline 1">
  <sequence format="r1" duration="{fcp(12.0)}" tcStart="{fcp(tc_start)}" tcFormat="NDF">
   <spine>{body}</spine>
  </sequence>
 </project></event></library>
</fcpxml>''')
    return path


GOOD = [
    ("C001", 2.8, 0, "um"),
    ("C001", 5.2, 1.5, "dead air"),
    ("C001", 8.65, 0, "keep"),
    ("C001", 4.05, 0, "KEEP - mid word"),
]


# ------------------------------------------------------------------------------ marker names


@pytest.mark.parametrize(
    "name,kind",
    [
        ("um", "filler"),
        ("Um", "filler"),
        ("uh - long one", "filler"),
        ("filler", "filler"),
        ("UMMM", "filler"),
        ("dead", "dead"),
        ("Dead air", "dead"),
        ("pause", "dead"),
        ("cut", "cut"),
        ("Cut here", "cut"),
        ("cut: before the laugh", "cut"),
        ("keep", "keep"),
        ("no cut", "keep"),
        ("No Cut!", "keep"),
        ("nocut", "keep"),
        ("don't cut", "keep"),
        ("don’t cut", "keep"),
        ("keep this breath", "keep"),
        ("Marker 1", None),
        ("", None),
        ("umbrella", None),
        ("cutaway idea", None),
        ("keeper", None),
        ("deadline", None),
    ],
)
def test_marker_names(name, kind):
    assert evaluate.kind_of(name) == kind


def test_a_default_named_marker_takes_its_label_from_the_note():
    assert evaluate.kind_of("Marker 3", "um") == "filler"
    assert evaluate.kind_of("um", "keep") == "filler"  # the name wins


# ------------------------------------------------------------------------------ reading labels


def test_marker_times_become_seconds_from_the_start_of_the_file(proj, tmp_path):
    lab = evaluate.read_labels(labels_file(tmp_path / "l.fcpxml", GOOD), proj.project)
    assert [(x.clip, x.kind) for x in lab.labels] == [
        ("C001", "filler"),
        ("C001", "keep"),
        ("C001", "dead"),
        ("C001", "keep"),
    ]
    um, keep_word, dead, keep = lab.labels
    assert um.start == pytest.approx(2.8, abs=FRAME) and um.end == um.start  # one-frame marker = a point
    assert dead.start == pytest.approx(5.2, abs=FRAME) and dead.end - dead.start == pytest.approx(1.5, abs=FRAME)
    assert keep.start == pytest.approx(8.65, abs=FRAME) and keep_word.text == "KEEP - mid word"
    assert lab.ignored == [] and lab.unmatched == [] and len(lab.sha) == 16


@pytest.mark.parametrize(
    "tc,tc_start,clip_in",
    [(3600.0, 3600.0, 0.0), (0.0, 0.0, 0.0), (51234.5, 3600.0, 0.0), (3600.0, 0.0, 2.0), (86399.0, 3600.0, 1.5)],
)
def test_source_time_does_not_depend_on_any_start_timecode(proj, tmp_path, tc, tc_start, clip_in):
    """Only differences inside the file are used: whatever the asset or timeline starts at, and
    wherever the clip was trimmed, a marker 5.2 s into the media is at 5.2 s."""
    f = labels_file(tmp_path / "l.fcpxml", [("C001", 5.2, 0, "um")], tc=tc, tc_start=tc_start, clip_in=clip_in)
    lab = evaluate.read_labels(f, proj.project)
    assert len(lab.labels) == 1 and lab.labels[0].start == pytest.approx(5.2, abs=FRAME)


def test_clip_that_wraps_its_video_and_old_style_src(proj, tmp_path):
    body = (
        f'<clip name="C001" offset="{fcp(3600)}" start="{fcp(10)}" duration="{fcp(12)}">'
        f'<video ref="r2" offset="{fcp(10)}" start="{fcp(3600)}" duration="{fcp(12)}"/>'
        f'<marker start="{fcp(10 + 2.8)}" duration="1001/30000s" value="um"/></clip>'
    )
    f = labels_file(tmp_path / "l.fcpxml", [], body=body)
    f.write_text(
        f.read_text()
        .replace('hasAudio="1">', 'hasAudio="1" src="file:///x/C001.mov">')
        .replace('<media-rep kind="original-media" src="file:///x/C001.mov"/>', "")
    )
    lab = evaluate.read_labels(f, proj.project)
    assert [round(x.start, 2) for x in lab.labels] == [pytest.approx(2.8, abs=FRAME)]


def test_markers_on_the_timeline_or_a_gap_label_the_clip_under_them(proj, tmp_path):
    body = (
        f'<gap offset="{fcp(3600)}" start="{fcp(3600)}" duration="{fcp(2)}">'
        f'<marker start="{fcp(3600 + 1)}" duration="1001/30000s" value="um"/>'  # nothing under it
        f'<asset-clip ref="r2" lane="1" offset="{fcp(3600 + 1.5)}" start="{fcp(3600 + 4)}" duration="{fcp(0.4)}"/>'
        f"</gap>"
        f'<asset-clip ref="r2" offset="{fcp(3602)}" start="{fcp(3600 + 1)}" duration="{fcp(8)}"/>'
        f'<gap offset="{fcp(3610)}" start="{fcp(3600)}" duration="{fcp(2)}">'
        f'<asset-clip ref="r2" lane="1" offset="{fcp(3600 + 0.5)}" start="{fcp(3600 + 9)}" duration="{fcp(1)}"/>'
        f'<marker start="{fcp(3600 + 1)}" duration="1001/30000s" value="keep"/></gap>'
    )
    f = labels_file(tmp_path / "l.fcpxml", [], body=body)
    f.write_text(
        f.read_text().replace(
            "<spine>", f'<marker start="{fcp(3600 + 5)}" duration="1001/30000s" value="dead"/><spine>'
        )
    )
    lab = evaluate.read_labels(f, proj.project)
    got = {x.kind: x.start for x in lab.labels}
    assert got["dead"] == pytest.approx(1 + (5 - 2), abs=FRAME)  # timeline 5 s is 3 s into a clip trimmed at 1 s
    assert got["keep"] == pytest.approx(9.5, abs=FRAME)  # on the connected clip over the gap
    assert lab.ignored == ["um (no clip under it)"]


def test_other_markers_other_media_and_repeats(proj, tmp_path):
    body = (
        f'<asset-clip ref="r2" offset="{fcp(3600)}" start="{fcp(3600)}" duration="{fcp(6)}">'
        f'<marker start="{fcp(3600 + 2.8)}" duration="1001/30000s" value="um"/>'
        f'<marker start="{fcp(3600 + 3.5)}" duration="1001/30000s" value="Marker 1"/>'
        f'<marker start="{fcp(3600 + 4)}" duration="1001/30000s" value="b-roll idea" note="temple"/></asset-clip>'
        f'<asset-clip ref="r2" offset="{fcp(3606)}" start="{fcp(3600)}" duration="{fcp(6)}">'
        f'<marker start="{fcp(3600 + 2.8)}" duration="1001/30000s" value="um"/></asset-clip>'  # same clip again
        f'<asset-clip ref="r9" offset="{fcp(3612)}" start="0s" duration="{fcp(3)}">'
        f'<marker start="{fcp(1)}" duration="1001/30000s" value="um"/></asset-clip>'
    )
    extra = '<asset id="r9" name="elsewhere.mov" start="0s" duration="10s" hasVideo="1" format="r1"><media-rep kind="original-media" src="file:///y/elsewhere.mov"/></asset>'
    lab = evaluate.read_labels(labels_file(tmp_path / "l.fcpxml", [], body=body, extra=extra), proj.project)
    assert len(lab.labels) == 1
    assert sorted(lab.ignored) == ["Marker 1", "b-roll idea"] and lab.unmatched == ["elsewhere.mov"]


def test_media_is_matched_by_file_name_when_the_folder_moved(proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", [("C001", 2.8, 0, "um")], src="/Volumes/Other Disk/trip/c001.MOV")
    assert [x.clip for x in evaluate.read_labels(f, proj.project).labels] == ["C001"]


def test_labels_made_on_a_roughcut_timeline_map_back(proj, tmp_path):
    """Import a RoughCut build into Resolve, mark it, export: the markers land on the same source times."""
    from roughcut import fcpxml
    from roughcut.build import MarkerCue
    from roughcut.timebase import seconds_to_frames

    proj.project.sources[0].info.tc_frames = 107892  # 01:00:00:00 at 29.97
    tl = proj.builder({"items": [{"clip": "C001", "in": 0.5, "out": 11.0}]}).build()
    assert len(tl.pieces) >= 3
    want = []
    for pc, into in ((tl.pieces[0], 0.4), (tl.pieces[-1], 0.7)):
        tl.markers.append(MarkerCue(pc.tl_start + seconds_to_frames(into, tl.rate), "um", "note"))
        want.append(pc.src_in + into)
    tl.markers = [m for m in tl.markers if m.note == "um"]
    out = fcpxml.write(tl, tmp_path / "rc.fcpxml")
    lab = evaluate.read_labels(out, proj.project)
    assert [x.kind for x in lab.labels] == ["filler", "filler"]
    assert [x.start for x in lab.labels] == [pytest.approx(w, abs=1.5 * FRAME) for w in want]


@pytest.mark.parametrize(
    "content,says",
    [
        ("not xml at all", "is not an FCPXML file"),
        ("<xmeml version='5'><sequence/></xmeml>", "starts with <xmeml>"),
        ("<fcpxml version='1.9'><resources/></fcpxml>", "has no labels"),
    ],
)
def test_wrong_files_get_one_clear_line(proj, tmp_path, content, says):
    f = tmp_path / "x.fcpxml"
    f.write_text(content)
    with pytest.raises(evaluate.LabelsError) as e:
        evaluate.run(proj.project, f)
    assert says in str(e.value) and "\n" not in str(e.value)


def test_no_labels_says_why(proj, tmp_path):
    with pytest.raises(evaluate.LabelsError, match="none named um, dead, cut or keep"):
        evaluate.run(proj.project, labels_file(tmp_path / "a.fcpxml", [("C001", 2.8, 0, "Marker 1")]))
    with pytest.raises(evaluate.LabelsError, match="is not in project"):
        other = labels_file(tmp_path / "b.fcpxml", [("C001", 2.8, 0, "um")], src="/y/other.mov")
        other.write_text(other.read_text().replace('name="C001.mov"', 'name="other.mov"'))
        evaluate.run(proj.project, other)


# ------------------------------------------------------------------------------ scoring


def _score(proj, tmp_path, markers):
    lab = evaluate.read_labels(labels_file(tmp_path / "l.fcpxml", markers), proj.project)
    return evaluate.score(proj.project, lab, evaluate.tighten_whole(proj.project, sorted({x.clip for x in lab.labels})))


def test_everything_labelled_and_everything_right(proj, tmp_path):
    res = _score(proj, tmp_path, GOOD + [("C001", 0.3, 0, "dead"), ("C001", 11.0, 0, "dead")])
    m = res.metrics
    assert all(ok for _, ok, _ in res.labels)
    assert m["fillers"] == {"labelled": 1, "removed": 1, "recall": 1.0, "removals": 1, "right": 1, "precision": 1.0}
    assert m["dead_air"]["recall"] == 1.0 and m["dead_air"]["precision"] == 1.0 and m["dead_air"]["removals"] == 3
    assert m["bad_cuts"] == {"labelled": 2, "bad": 0}
    assert m["cuts"]["labelled"] == 0 and m["cuts"]["precision"] is None


def test_missed_filler_unasked_removal_and_bad_cut(proj, tmp_path):
    res = _score(
        proj,
        tmp_path,
        [
            ("C001", 2.8, 0, "um"),  # removed
            ("C001", 9.35, 0, "um"),  # between "and" and "ate": nothing is cut there -> missed
            ("C001", 6.0, 0, "keep"),  # inside the long pause -> bad cut
            ("C001", 0.3, 0, "dead"),
        ],
    )
    m = res.metrics
    assert m["fillers"]["recall"] == 0.5 and m["fillers"]["precision"] == 1.0
    assert m["bad_cuts"] == {"labelled": 1, "bad": 1}
    assert m["dead_air"]["removals"] == 3 and m["dead_air"]["right"] == 1  # lead-in right, pause bad, tail unlabelled
    assert m["dead_air"]["precision"] == pytest.approx(1 / 3, abs=1e-3)
    verdicts = sorted(r.verdict for r in res.removals)
    assert verdicts == ["bad", "right", "right", "unlabelled"]
    missed = [d for lab, ok, d in res.labels if not ok]
    assert missed[0] == "left in" or "BAD CUT" in missed[0]
    assert any("BAD CUT" in d and "pause" in d for d in missed)


def test_cut_labels_are_matched_within_three_frames(proj, tmp_path):
    tl = evaluate.tighten_whole(proj.project, ["C001"])
    pause = next(r for r in tl.removed if "pause" in r.reason)
    res = _score(
        proj,
        tmp_path,
        [
            ("C001", pause.start + 2 * FRAME, 0, "cut"),  # 2 frames off: on it
            ("C001", pause.end - 5 * FRAME, 0, "cut"),  # 5 frames off: not
            ("C001", 9.35, 0, "cut here"),  # no cut anywhere near
        ],
    )
    oks = [ok for _, ok, _ in res.labels]
    assert oks == [True, False, False]
    assert res.metrics["cuts"]["recall"] == pytest.approx(1 / 3, abs=1e-3)
    assert res.metrics["cuts"]["made"] >= 4 and res.metrics["cuts"]["right"] == 1
    assert "frames away" in res.labels[1][2]
    # A pause removal with a cut label on its edge is asked for.
    assert next(r for r in res.removals if "pause" in r.reason).verdict == "right"


def test_a_keep_label_a_cut_lands_within_three_frames_of_is_a_bad_cut(proj, tmp_path):
    tl = evaluate.tighten_whole(proj.project, ["C001"])
    pause = next(r for r in tl.removed if "pause" in r.reason)
    near = _score(proj, tmp_path, [("C001", pause.start - 2 * FRAME, 0, "keep")])
    far = _score(proj, tmp_path, [("C001", pause.start - 6 * FRAME, 0, "keep")])
    assert near.metrics["bad_cuts"]["bad"] == 1 and far.metrics["bad_cuts"]["bad"] == 0


def test_a_range_label_counts_when_at_least_half_of_it_is_removed(proj, tmp_path):
    res = _score(
        proj,
        tmp_path,
        [
            ("C001", 5.2, 1.5, "dead"),  # inside the removed pause
            ("C001", 3.9, 1.5, "dead"),
        ],
    )  # mostly "we walked"
    assert [ok for _, ok, _ in res.labels] == [False, True]  # sorted by time


# ------------------------------------------------------------------------------ baseline


def test_first_run_stores_a_baseline_and_the_next_one_matches(proj, tmp_path):
    f = labels_file(tmp_path / "trip labels.fcpxml", GOOD)
    first = evaluate.run(proj.project, f)
    out = proj.project.root / "eval" / "trip-labels"
    assert first["status"] == "first" and first["dir"] == out
    base = json.loads((out / "baseline.json").read_text())
    assert base["metrics"]["fillers"]["recall"] == 1.0 and len(base["labels"]) == 4
    assert "| C001 | 2.8" in (out / "report.md").read_text()
    again = evaluate.run(proj.project, f)
    assert again["status"] == "same" and again["worse"] == []
    history = [json.loads(line) for line in (out / "history.jsonl").read_text().splitlines()]
    assert [h["status"] for h in history] == ["first", "same"] and [h["accepted"] for h in history] == [True, False]


def _worse_settings(proj):
    proj.project.workspace.settings.fillers = []  # the "um" is no longer a filler


def test_a_worse_result_is_a_regression_and_leaves_the_baseline_alone(proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    evaluate.run(proj.project, f)
    before = (proj.project.root / "eval" / "l" / "baseline.json").read_text()
    _worse_settings(proj)
    r = evaluate.run(proj.project, f)
    assert r["status"] == "regression"
    assert any("C001 2.8" in w and "filler no longer removed" in w for w in r["worse"])
    assert (proj.project.root / "eval" / "l" / "baseline.json").read_text() == before
    assert "## WORSE than the baseline" in (proj.project.root / "eval" / "l" / "report.md").read_text()
    # Accepting it makes it the baseline; the next run matches.
    assert evaluate.run(proj.project, f, accept=True)["status"] == "regression"
    assert evaluate.run(proj.project, f)["status"] == "same"


def test_a_new_unasked_removal_and_a_new_bad_cut_are_regressions(proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    proj.project.workspace.settings.min_pause = 3.0  # baseline: the 2 s pause stays
    assert evaluate.run(proj.project, f)["status"] == "first"
    proj.project.workspace.settings.min_pause = 0.2  # now the breath before "and" goes too
    proj.project.workspace.settings.pause_keep = 0.03
    r = evaluate.run(proj.project, f)
    assert r["status"] == "regression"
    assert any("BAD CUT" in w for w in r["worse"])  # the keep at 8.65
    assert any("dead air now removed" in b for b in r["better"])


def test_better_is_reported_but_only_kept_with_accept(proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    _worse_settings(proj)
    evaluate.run(proj.project, f)
    proj.project.workspace.settings.fillers = Settings().fillers
    r = evaluate.run(proj.project, f)
    assert r["status"] == "better" and any("filler now removed" in b for b in r["better"]) and not r["accepted"]
    assert evaluate.run(proj.project, f, accept=True)["accepted"]
    assert evaluate.run(proj.project, f)["status"] == "same"


def test_changed_labels_are_not_compared(proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    evaluate.run(proj.project, f)
    labels_file(f, GOOD[:2])
    assert evaluate.run(proj.project, f)["status"] == "labels-changed"
    assert evaluate.run(proj.project, f, accept=True)["status"] == "labels-changed"
    assert evaluate.run(proj.project, f)["status"] == "same"


# ------------------------------------------------------------------------------ the command


@pytest.fixture
def cli(proj, monkeypatch):
    from roughcut import cli as cli_mod

    monkeypatch.setattr(cli_mod, "_proj", lambda name: proj.project)
    try:
        runner = CliRunner(mix_stderr=False)  # click < 8.2
    except TypeError:
        runner = CliRunner()  # stderr is always separate
    return lambda *args: runner.invoke(cli_mod.main, ["eval", "t", *map(str, args)])


def test_command_prints_the_scores_and_passes(cli, proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    r = cli(f)
    assert r.exit_code == 0, r.output
    assert "4 labels on 1 clip" in r.output
    assert "fillers   recall 100% (1 of 1 labelled removed)" in r.output
    assert "bad cuts  0 of 2 keep labels were cut into" in r.output
    assert "Stored as the baseline" in r.output
    assert "Same as the baseline." in cli(f).output


def test_command_fails_loudly_on_a_regression(cli, proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    cli(f)
    _worse_settings(proj)
    r = cli(f)
    assert r.exit_code == 1
    assert (
        "REGRESSION: 3 things got worse than the baseline:" in r.stderr
    )  # the um, and a new pause cut each side of it
    assert r.stderr.strip().endswith("run again with --accept.")
    assert "C001 2.80s: filler no longer removed" in r.stderr and "The baseline was not changed" in r.stderr
    assert "recall 0% (0 of 1 labelled removed)  (was 100%)" in r.output
    ok = cli(f, "--accept")
    assert ok.exit_code == 0 and "Stored as the new baseline anyway" in ok.stderr
    assert cli(f).exit_code == 0


def test_command_fails_when_the_labels_changed_until_accepted(cli, proj, tmp_path):
    f = labels_file(tmp_path / "l.fcpxml", GOOD)
    cli(f)
    labels_file(f, GOOD[:2])
    r = cli(f)
    assert r.exit_code == 1 and "labels file has changed" in r.stderr
    assert cli(f, "--accept").exit_code == 0 and cli(f).exit_code == 0


def test_command_gives_one_line_for_a_bad_file(cli, tmp_path):
    f = tmp_path / "x.fcpxml"
    f.write_text("nope")
    r = cli(f)
    assert r.exit_code == 1 and "Traceback" not in r.output + r.stderr
    assert "x.fcpxml is not an FCPXML file" in r.stderr
