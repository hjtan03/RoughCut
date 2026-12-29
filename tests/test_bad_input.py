"""Odd or damaged input ends in one clear message (or is handled), never a hang, a traceback or a
quietly wrong result. Each test is a case from the audit."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from roughcut import cachefile, doctor, fcpxml, style, taste
from roughcut import transcribe as tr
from roughcut.build import BuildError
from roughcut.config import Workspace
from roughcut.overlays import _frames, resolve_style
from roughcut.plan import Plan, PlanError
from roughcut.project import Project, Source
from roughcut.report import write_report

from .conftest import media_info, words_from

ITEM = {"clip": "C001", "in": 1.0, "out": 3.0, "tighten": False, "snap": False}


@pytest.fixture
def ws(tmp_path) -> Workspace:
    return Workspace.init(tmp_path / "ws")


def test_two_vlogs_never_share_a_folder(ws):
    """Titles without a-z0-9 all became "ref", and the second vlog was scored from the first's video."""
    a = style._new_ref_dir(ws, "東京の朝", "https://example.com/1")
    b = style._new_ref_dir(ws, "大阪の夜", "https://example.com/2")
    assert a != b
    plain = style._new_ref_dir(ws, "My Vlog", "https://example.com/3")
    assert plain.name == "my-vlog"
    cachefile.write_json(plain / "meta.json", {"url": "https://example.com/3"})
    assert style._new_ref_dir(ws, "My Vlog", "https://example.com/3") == plain  # the same one again
    assert style._new_ref_dir(ws, "My Vlog", "https://example.com/4") != plain


@pytest.mark.parametrize("decode", ["shots.decode_stats(p, 30)", "quality.measure(p)"])
def test_a_clip_with_thousands_of_errors_does_not_hang(decode, tmp_path, monkeypatch):
    """ffmpeg stopped at a full error pipe that was only read once the picture had ended."""
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text("#!/bin/sh\nyes 'bad frame' | head -n 50000 >&2\nexit 1\n")
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    code = (
        "from pathlib import Path; from roughcut import shots, quality\n"
        f"p = Path('x.mp4')\ntry: {decode}\nexcept RuntimeError as e: print('said:', e)"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert "could not decode x.mp4: " in r.stdout and "bad frame" in r.stdout, r.stderr


def test_control_characters_do_not_break_the_timeline(fake, tmp_path):
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so")]))
    plan = {
        "title": "a\x07b\ufffe",
        "items": [{**ITEM, "why": "bell \x07 and \x00"}],
        "markers": [{"at": {"item": 1}, "note": "half \ud800 pair \x1b[31m"}],
    }
    tl = fake.builder(plan).build()
    out = fcpxml.write(tl, tmp_path / "t.fcpxml")
    marker = ET.parse(out).getroot().find(".//marker")
    assert marker is not None and "pair [31m" in marker.get("value", "")
    write_report(fake.project, tl, tmp_path / "report.md", {}, {}, {}, {}, [], [])


def test_a_timeline_that_fails_its_check_is_not_left_behind(fake, tmp_path, monkeypatch):
    fake.add("C001", 10.0, [])
    tl = fake.builder({"items": [ITEM]}).build()

    def fail(path, _tl):
        raise fcpxml.FCPXMLCheckError("no")

    monkeypatch.setattr(fcpxml, "verify", fail)
    with pytest.raises(fcpxml.FCPXMLCheckError):
        fcpxml.write(tl, tmp_path / "t.fcpxml")
    assert list(tmp_path.glob("*fcpxml*")) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"color": 5},
        {"color": "#GGGGGG"},
        {"pos": ["x"]},
        {"font": 7},
        {"margin": None},
        {"size": 1e6},
        {"size": "big"},
        {"fade": 1000},
        {"animation": "spin"},
        {"preset": "nope"},
        {"preset": ["x"]},
    ],
)
def test_a_bad_label_style_is_one_line_naming_the_label(fake, bad):
    fake.add("C001", 10.0, [])
    plan = {"items": [ITEM], "labels": [{"text": "hi", "at": {"item": 1}, "style": bad}]}
    with pytest.raises(BuildError) as e:
        fake.builder(plan).build()
    assert len(e.value.errors) == 1 and e.value.errors[0].startswith("labels[1]: ")


def test_a_long_fade_is_made_one_frame_at_a_time(monkeypatch):
    """Five seconds of fade at 4K were made before the first frame was written: gigabytes."""
    from fractions import Fraction

    from roughcut import overlays

    made = []
    real = overlays._with_alpha
    monkeypatch.setattr(overlays, "_with_alpha", lambda *a: made.append(1) or real(*a))
    frames = _frames("hi", resolve_style({"fade": 5, "case": None}), 64, 36, 600, Fraction(30))
    shown = 0
    for n, (_im, hold) in enumerate(frames, start=1):
        shown += hold
        assert len(made) <= n
    assert shown == 600


@pytest.mark.parametrize("size", [{"width": 80000}, {"height": 80000}, {"width": 2}])
def test_timeline_size_has_limits(size):
    with pytest.raises(PlanError, match="whole number of pixels from 16 to 16384"):
        Plan.from_dict({"items": [ITEM], "timeline": size})


@pytest.mark.parametrize(
    "text", ["{ broken", "[]", '{"sources": 5}', '{"sources": [{"id": "C001"}]}', '{"sources": [7]}']
)
def test_a_damaged_project_file_is_named(ws, text):
    f = ws.projects_dir / "trip" / "project.json"
    f.parent.mkdir(parents=True)
    f.write_text(text)
    with pytest.raises(ValueError, match=r"project\.json .*roughcut new trip"):
        Project.load(ws, "trip")


@pytest.mark.parametrize("text", ["{ broken", "[]", '{"rules": 5}', '{"rules": ["x"]}', '{"label_styles": []}'])
def test_a_damaged_taste_file_is_named(ws, text):
    taste.taste_file(ws).write_text(text)
    with pytest.raises(ValueError, match=r"taste\.json"):
        taste.load(ws)


@pytest.mark.parametrize("text", ["{ broken", "[]", '{"words": [[1]]}', '{"words": [[0, 1, 5]]}'])
def test_a_damaged_sidecar_is_named(tmp_path, text):
    video = tmp_path / "a.mov"
    tr.sidecar_path(video).write_text(text)
    with pytest.raises(ValueError, match=r"a\.mov\.words\.json is not a transcript"):
        tr._sidecar(video)


def test_text_in_lists_stays_on_its_line(fake, tmp_path):
    src = Source(id="C001", path="/x/new\nline.mp4", info=media_info(path="/x/new\nline.mp4"))
    assert src.name == "new?line.mp4"
    fake.add("C001", 10.0, [])
    tl = fake.builder({"items": [{**ITEM, "why": "a | b\nc", "review": "x | y\nz"}]}).build()
    write_report(fake.project, tl, tmp_path / "report.md", {}, {}, {}, {}, [], [])
    row = next(ln for ln in (tmp_path / "report.md").read_text().splitlines() if ln.startswith("| 1 |"))
    assert r"a \| b c" in row and r"x \| y z" in row


def test_doctor_names_an_old_yt_dlp(monkeypatch, capsys):
    assert doctor._date("2026.03.17") < doctor._date(doctor.YTDLP_SAFE) < doctor._date("2026.12.12")
    monkeypatch.setattr(doctor, "ytdlp_version", lambda: "2026.03.17")
    doctor.run_checks(None)
    assert "yt-dlp 2026.03.17" in (out := capsys.readouterr().out) and "update it" in out


def test_a_good_sidecar_still_reads(tmp_path):
    video = tmp_path / "a.mov"
    tr.sidecar_path(video).write_text(json.dumps({"words": [[0.1, 0.4, "hello"]]}))
    assert [w.text for w in tr._sidecar(video).words] == ["hello"]
