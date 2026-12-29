"""A taste rule that sets a setting applies wherever that setting is used, not only in check/build."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import evaluate, taste
from roughcut.cli import main

from .conftest import FakeProject, words_from

# Talking with a 2 s pause (5.0–7.0).
WORDS = [
    (1.0, 1.4, "so"),
    (1.5, 2.0, "today"),
    (2.1, 2.6, "we"),
    (2.7, 5.0, "walked"),
    (7.0, 7.5, "to"),
    (7.6, 8.5, "Shibuya"),
]


def _pieces(tl) -> list[tuple[float, float]]:
    return [(round(p.src_in, 1), round(p.src_out, 1)) for p in tl.pieces]


def test_eval_tightens_with_the_same_rules_as_the_build(tmp_path, monkeypatch):
    """With the rule "only cut pauses of 3 s or more" the build left a 2 s pause in, but `roughcut
    eval` scored a tightening that cut it: it read roughcut.toml alone."""
    fake = FakeProject(tmp_path)
    fake.add("C001", 10.0, words_from(WORDS))
    real = evaluate.Builder

    def builder(project, plan):
        b = real(project, plan)
        b._analysis, b._audio = fake.analyses, fake.audio
        return b

    monkeypatch.setattr(evaluate, "Builder", builder)

    assert len(evaluate.tighten_whole(fake.project, ["C001"]).pieces) == 2  # default: the pause is cut
    taste.add_rule(fake.project.workspace, "leave my pauses alone", key="tighten.min_pause", value=3)

    scored = evaluate.tighten_whole(fake.project, ["C001"])
    built = fake.builder(
        {"title": "t", "items": [{"clip": "C001", "in": 0, "out": 10.0, "tighten": True, "punch": "none"}]}
    ).build()
    assert len(scored.pieces) == 1 and _pieces(scored) == _pieces(built)
    assert taste.settings_for(fake.project).min_pause == 3.0
    assert fake.project.workspace.settings.min_pause != 3.0  # roughcut.toml itself is untouched


def test_eval_records_the_settings_it_really_used(tmp_path):
    fake = FakeProject(tmp_path)
    taste.add_rule(fake.project.workspace, "leave my pauses alone", key="tighten.min_pause", value=3)
    snap = evaluate.snapshot(fake.project, evaluate.Labels(sha="x"), evaluate.Result())
    assert snap["settings"]["min_pause"] == 3.0


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_broll_length_rule_reaches_the_draft(tmp_path):
    """`pacing.broll_max` is described as "longest b-roll shot the draft keeps", and the draft
    ignored it."""
    footage = tmp_path / "footage"
    footage.mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "smptebars=s=320x180:r=30:d=8",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            "8",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(footage / "a.mp4"),
        ],
        check=True,
    )
    ws = tmp_path / "ws"
    ws.mkdir()

    def rc(*args) -> str:
        cwd = os.getcwd()
        os.chdir(ws)
        try:
            res = CliRunner().invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    def lengths() -> list[float]:
        rc("draft", "p", "--force")
        plan = json.loads((ws / "projects" / "p" / "plan.json").read_text())
        return [round(it["out"] - it["in"], 2) for it in plan["items"]]

    rc("init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    rc("new", "p", str(footage))
    rc("ingest", "p")
    before = lengths()
    assert before and max(before) > 1.5
    rc("taste", "add", "b-roll never longer than 1.5 s", "--key", "pacing.broll_max", "--value", "1.5")
    assert lengths() == [1.5] * len(before)
