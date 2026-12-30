"""Opening pace, body pace and the longest stretch without talking: the numbers, and how the report
puts them."""

from __future__ import annotations

import pytest

from roughcut.metrics import (
    METRICS,
    ShotList,
    compare,
    longest_quiet,
    pace_lines,
    pace_metrics,
    shot_metrics,
    talk_spans,
    timeline_metrics,
)
from roughcut.transcribe import Word

from .conftest import FakeProject


def test_opening_is_the_first_two_minutes_and_body_is_the_rest():
    # A shot every 2 s for 2 minutes (59 cuts), then every 10 s for 5 minutes (30 cuts).
    starts = [float(t) for t in [*range(0, 120, 2), *range(120, 420, 10)]]
    m = pace_metrics(starts, 420.0)
    assert m == {"pacing.opening_cuts_per_min": 29.5, "pacing.body_cuts_per_min": 6.0}


def test_a_cut_exactly_at_two_minutes_belongs_to_the_body():
    m = pace_metrics([0.0, 60.0, 120.0, 180.0], 240.0)
    assert m == {"pacing.opening_cuts_per_min": 0.5, "pacing.body_cuts_per_min": 1.0}


def test_a_short_video_has_an_opening_pace_over_its_own_length_and_no_body():
    assert pace_metrics([0.0, 10.0, 20.0, 30.0], 40.0) == {"pacing.opening_cuts_per_min": 4.5}
    # 20 s after the opening is too little to call a pace.
    assert "pacing.body_cuts_per_min" not in pace_metrics([0.0, 125.0], 140.0)
    assert "pacing.body_cuts_per_min" in pace_metrics([0.0, 125.0], 150.0)
    assert pace_metrics([], 100.0) == {} and pace_metrics([0.0], 0.0) == {}


def test_shot_metrics_carry_the_pace_and_every_key_is_a_known_metric():
    m = shot_metrics(ShotList([2.0] * 100, [2.0 * k for k in range(100)], [], 0, 200.0))
    assert m["pacing.opening_cuts_per_min"] == 29.5 and m["pacing.body_cuts_per_min"] == 30.0
    assert set(m) <= set(METRICS) and "speech.longest_quiet" in METRICS


@pytest.mark.parametrize(
    "talk, total, want",
    [
        ([(2.0, 5.0), (6.0, 9.0), (30.0, 31.0)], 40.0, (21.0, 9.0)),
        ([(10.0, 20.0)], 60.0, (40.0, 20.0)),  # after the last word
        ([(25.0, 30.0)], 31.0, (25.0, 0.0)),  # before the first
        ([(30.0, 31.0), (2.0, 5.0), (4.0, 9.0)], 31.0, (21.0, 9.0)),  # any order, overlapping
        ([(0.0, 50.0), (10.0, 12.0)], 50.0, (0.0, 0.0)),  # a word inside a longer one opens no gap
        ([], 12.0, (12.0, 0.0)),
        ([(-3.0, 4.0), (8.0, 99.0)], 20.0, (4.0, 4.0)),  # clipped to the video
    ],
)
def test_the_longest_stretch_without_talking(talk, total, want):
    assert longest_quiet(talk, total) == pytest.approx(want)


def words(*spans: tuple[float, float]) -> list[Word]:
    return [Word(text=f"w{k}", start=a, end=b) for k, (a, b) in enumerate(spans)]


def edit(tmp_path, items, talk):
    fake = FakeProject(tmp_path)
    fake.add("C001", 400.0, words(*talk))
    fake.add("C002", 400.0, [])
    return fake.builder({"items": items}).build()


def test_an_edits_quiet_stretch_is_measured_on_the_timeline_not_in_the_clips(tmp_path):
    """Two bits of talking 100 s apart in the camera file, cut next to 12 s of b-roll."""
    tl = edit(
        tmp_path,
        [
            {"clip": "C001", "in": 10.0, "out": 14.0, "tighten": False, "snap": False},
            {"clip": "C002", "in": 5.0, "out": 17.0, "snap": False},
            {"clip": "C001", "in": 110.0, "out": 114.0, "tighten": False, "snap": False},
        ],
        [(10.5, 11.0), (11.2, 13.5), (110.5, 113.5)],
    )
    spans = talk_spans(tl)
    assert spans[0] == pytest.approx((0.5, 1.0), abs=0.05) and spans[-1] == pytest.approx((16.5, 19.5), abs=0.05)
    m = timeline_metrics(tl)
    assert m["speech.longest_quiet"] == pytest.approx(13.0, abs=0.1)  # 13.5 in the clip to 110.5, across the b-roll
    lines = pace_lines(tl, m)
    assert lines[0].startswith("- Opening pace: **6 cuts a minute** over the whole edit (0:20")
    assert "so there is no body pace" in lines[0]
    assert lines[-1] == "- Longest stretch without talking: **13 s**, from 0:03.5 to 0:16.5."


def test_a_long_edit_reports_opening_and_body(tmp_path):
    items = [{"clip": "C002", "in": 3.0 * k, "out": 3.0 * k + 3.0, "snap": False} for k in range(40)]  # 2 minutes
    items += [{"clip": "C002", "in": 130.0 + 12 * k, "out": 142.0 + 12 * k, "snap": False} for k in range(10)]
    tl = edit(tmp_path, items, [])
    m = timeline_metrics(tl)
    # 40 shots of 3 s, then 10 of 12 s. The 41st shot starts a frame before 2:00, so its cut is the
    # opening's 40th, and 9 cuts are left for the 2 minutes of body.
    assert m["pacing.opening_cuts_per_min"] == 20.0 and m["pacing.body_cuts_per_min"] == 4.5
    lines = pace_lines(tl, m)
    assert lines[0].startswith("- Opening pace (first 2 minutes): **") and lines[1].startswith(
        "- Body pace (after that): **"
    )
    assert lines[2] == "- Nobody talks in this edit."


def test_the_style_check_compares_the_three_numbers_with_the_references():
    ours = {"pacing.opening_cuts_per_min": 12.0, "pacing.body_cuts_per_min": 18.0, "speech.longest_quiet": 70.0}
    target = {"pacing.opening_cuts_per_min": 27.0, "pacing.body_cuts_per_min": 18.0, "speech.longest_quiet": 30.0}
    rows = {label: verdict for label, _o, _t, verdict in compare(ours, target)}
    assert rows == {
        "cuts per minute in the first 2 minutes (/min)": "much lower",
        "cuts per minute after the first 2 minutes (/min)": "ok",
        "longest stretch without talking (s)": "much higher",
    }


def test_the_report_has_a_pace_section(tmp_path):
    from roughcut.report import write_report

    fake = FakeProject(tmp_path)
    fake.add("C001", 400.0, words((10.5, 13.5)))
    tl = fake.builder({"items": [{"clip": "C001", "in": 10.0, "out": 20.0, "tighten": False}]}).build()
    out = write_report(fake.project, tl, tmp_path / "report.md", {}, timeline_metrics(tl), {}, {}, [], [])
    text = out.read_text()
    assert "## Pace\n\n- Opening pace: **0 cuts a minute** over the whole edit" in text
    assert "- Longest stretch without talking: **6 s**, from 0:03.5 to 0:10.0." in text
