"""What a fresh agent tripped over while editing a 150-clip trip with nothing but the skill."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from roughcut import cli
from roughcut.overlays import render_text, resolve_style
from roughcut.pack import repeated_lines, repeats_section
from roughcut.report import _style_name, write_report
from roughcut.transcribe import join_words

from .conftest import words_from


def _rows(fake, tmp_path, items) -> list[list[str]]:
    tl = fake.builder({"items": items}).build()
    path = tmp_path / "report.md"
    write_report(fake.project, tl, path, {}, {}, {}, {}, [], [])
    table = path.read_text().split("## Timeline")[1].split("\n## ")[0]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in table.splitlines() if ln.startswith("| ")][1:]


def test_an_item_keeps_its_why_after_another_from_the_same_clip(fake, tmp_path):
    """Two teaser moments from one clip in a row: the second was listed without its reason."""
    said = [(0.5 + k, 0.9 + k, "word") for k in range(12)]
    fake.add("C001", 14.0, words_from(said))
    rows = _rows(
        fake,
        tmp_path,
        [
            {"clip": "C001", "in": 0.4, "out": 3.0, "tighten": False, "why": "the first moment"},
            {"clip": "C001", "in": 7.4, "out": 10.0, "tighten": False, "why": "the second moment"},
        ],
    )
    assert [(r[0], r[5]) for r in rows] == [("1", "the first moment"), ("2", "the second moment")]


def test_a_later_piece_of_one_item_has_no_why_of_its_own(fake, tmp_path):
    fake.add("C001", 14.0, words_from([(1.0, 1.4, "so"), (1.4, 1.9, "today"), (6.0, 6.4, "we"), (6.4, 6.9, "go")]))
    rows = _rows(fake, tmp_path, [{"clip": "C001", "in": 0.9, "out": 7.0, "why": "the plan"}])
    assert [(r[0], r[5]) for r in rows] == [("1", "the plan"), ("1", "")]


@pytest.mark.parametrize(
    ("style", "name"),
    [
        ("place", "place"),
        ({"preset": "place"}, "place"),
        ({"preset": "place", "case": "title", "size": 0.08}, "place (changed: case, size)"),
        ({"size": 0.08}, "own style"),
    ],
)
def test_the_report_names_the_preset_a_label_came_from(style, name):
    assert _style_name(style) == name


def test_case_none_draws_a_label_as_typed():
    def drawn(case):
        st = {**resolve_style({"preset": "place", "case": case}), "shadow": 0}
        return render_text("Ramen under the Tracks", st, 640, 360).tobytes()

    assert drawn("none") == drawn(None)
    assert drawn("none") not in (drawn("title"), drawn("lower"))


def test_a_number_written_in_two_pieces_is_one_number():
    assert join_words(["about", "20", ",000", "steps"]) == "about 20,000 steps"
    assert join_words(["8", ".5", "out", "of", "10"]) == "8.5 out of 10"
    assert join_words(["in", "2024", "we", "paid", "20", "30", "yen"]) == "in 2024 we paid 20 30 yen"


def test_lines_said_in_several_clips_are_listed_once():
    said = [
        ("C001", 1.0, "So today we landed in Tokyo at noon."),
        ("C001", 9.0, "So today we landed in Tokyo at noon."),
        ("C002", 2.0, "okay let's go"),  # too short to mean anything
        ("C003", 2.0, "okay let's go"),
        ("C003", 4.0, "so today we've landed in Tokyo at noon"),
        ("C004", 1.0, "This is the best bowl of the whole week."),
        ("C005", 1.0, "I said it in this clip only, twice."),
        ("C005", 8.0, "I said it in this clip only, twice."),
    ]
    assert repeated_lines(said) == [
        ("So today we landed in Tokyo at noon.", [("C001", 1.0), ("C001", 9.0), ("C003", 4.0)])
    ]
    assert "- “So today we landed in Tokyo at noon.”: C001 1.0, C001 9.0, C003 4.0" in repeats_section(said)
    assert repeats_section(said[3:4]) == []


def test_an_empty_taste_says_so(tmp_path, monkeypatch):
    runner = CliRunner()
    assert runner.invoke(cli.main, ["init", str(tmp_path)]).exit_code == 0
    monkeypatch.chdir(tmp_path)
    out = runner.invoke(cli.main, ["taste", "show"]).output
    assert "No taste yet" in out and "targets:" not in out
    assert runner.invoke(cli.main, ["taste", "add", "never longer than 4 s on a sign"]).exit_code == 0
    assert "4 s on a sign" in runner.invoke(cli.main, ["taste", "show"]).output
