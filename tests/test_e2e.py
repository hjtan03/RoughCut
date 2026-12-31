"""End to end on synthesized footage: init -> new -> ingest -> pack -> draft -> build -> where/frames.

Transcription uses the sidecar backend (true word timings written by make_test_footage.py), so no
Whisper model is needed. Set ROUGHCUT_FCPXML_DTD=/path/to/FCPXMLv1_9.dtd to also validate against
Apple's DTD (lxml required).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.cli import main

from .fcpxml_reader import read


@pytest.fixture(scope="module")
def built(footage, tmp_path_factory):
    ws = tmp_path_factory.mktemp("ws")
    runner = CliRunner()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(ws)
        try:
            res = runner.invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    rc("init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(
        toml.read_text()
        .replace('transcriber = "auto"', 'transcriber = "sidecar"')
        .replace("music_dirs = []", 'music_dirs = ["music"]')
    )
    (ws / "music").mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=f=220:d=40",
            "-ac",
            "2",
            str(ws / "music" / "lofi_song.mp3"),
        ],
        check=True,
    )
    out = {"new": rc("new", "trip", str(footage))}
    rc("ingest", "trip")
    out["pack"] = rc("pack", "trip")
    out["pack_again"] = rc("pack", "trip", "--no-sheets")
    rc("draft", "trip")
    out["check_draft"] = rc("check", "trip")
    plan = {
        "schema": "roughcut.plan/1",
        "title": "Trip Day 1",
        "captions": "spoken",
        "items": [
            {"clip": "C002", "in": 14.3, "out": 17.5, "why": "teaser", "section": "teaser"},
            {"black": 0.7, "why": "beat"},
            {"clip": "C001", "in": 0.4, "out": 3.1, "why": "arrival"},
            {"clip": "C002", "in": 1.0, "out": 8.9, "why": "intro"},
            {"clip": "C003", "in": 0.2, "out": 3.2, "why": "street", "volume_db": "mute"},
            {"clip": "C002", "in": 9.3, "out": 11.0, "why": "laugh", "review": "too loud?"},
            {"clip": "C002", "in": 14.2, "out": 21.6, "why": "tofu", "punch": 1.15},
        ],
        "labels": [
            {"text": "📍 taipei", "at": {"clip": "C001", "t": 0.8}, "style": "place", "chapter": True},
            {"text": "day 1", "at": {"item": 3}, "dur": 1.5, "style": "day", "chapter": True},
            {"text": "stinky tofu", "at": {"clip": "C002", "t": 15.0, "item": 7}, "style": "note"},
        ],
        "markers": [{"at": {"clip": "C002", "t": 20.0, "item": 7}, "note": "CTA here"}],
        "music": [{"file": "lofi", "from": {"item": 1}, "to": {"item": 3}, "gain_db": -20}],
    }
    (ws / "projects" / "trip" / "plan.json").write_text(json.dumps(plan))
    out["build"] = rc("build", "trip")
    st = json.loads((ws / "projects" / "trip" / "out" / "v1" / "timeline.json").read_text())
    tofu = next(e for e in st["elements"] if e.get("item") == 7 and "stinky tofu" in e.get("words", ""))
    out["where"] = rc("where", "trip", f"{tofu['at'] + tofu['dur'] / 2:.2f}")
    out["frames"] = rc("frames", "trip")
    return ws, out


def test_clips_ordered_by_capture_time(built):
    _, out = built
    lines = [ln for ln in out["new"].splitlines() if ln.strip().startswith("C0")]
    assert "C_portrait" in lines[0] and "A_talk" in lines[1] and "B_broll" in lines[2]


def test_pack_says_what_it_wrote_and_what_comes_next(built):
    ws, out = built
    analysis = ws / "projects" / "trip" / "analysis"
    sheets = len(list((analysis / "sheets").glob("*.jpg")))
    assert f"wrote projects/trip/analysis/footage.md and {sheets} contact sheets" in out["pack"]
    assert "Next: read it, then name the scenes: roughcut scenes trip" in out["pack"]
    # The second run made no sheets, and said it had written them all.
    assert "footage.md (the contact sheets are left as they were)" in out["pack_again"]
    assert (analysis / "overview_01.jpg").is_file() and not (analysis / "overview_02.jpg").exists()
    md = (analysis / "footage.md").read_text()
    assert "`overview_01.jpg` … in this folder show every clip at a glance" in md
    assert re.search(r"^b-roll: \d+:\d\d\.\d in \d+ stretch(es)? nobody talks over", md, re.M)


def test_footage_md(built):
    ws, _ = built
    md = (ws / "projects" / "trip" / "analysis" / "footage.md").read_text()
    assert "── cut 9.01" in md  # camera cut inside A_talk
    assert "cut 6." not in md  # the 2-frame flash in B_broll is not a cut
    import re

    assert re.search(r"♪ (9\.[6-9]|10\.0)", md)  # the laugh (noise is random: start varies by ±0.1 s)
    assert "um" in md and "portrait" in md
    assert len(list((ws / "projects" / "trip" / "analysis" / "sheets").glob("*.jpg"))) == 3


def test_draft_drops_false_start_and_dark_shot(built):
    ws, out = built
    from roughcut.config import Workspace
    from roughcut.draft import draft as make_draft
    from roughcut.project import Project

    d = make_draft(Project.load(Workspace.load(ws), "trip"))
    reasons = " ".join(r["reason"] for r in d["rejected"])
    assert "earlier take" in reasons and "very dark" in reasons
    assert any("reaction" in it["why"] for it in d["items"])
    assert out["check_draft"].startswith("OK")


def test_outputs_exist(built):
    ws, out = built
    v = ws / "projects" / "trip" / "out" / "v1"
    for name in (
        "Trip_Day_1.fcpxml",
        "Trip_Day_1.srt",
        "chapters.txt",
        "Trip_Day_1_preview.mp4",
        "Trip_Day_1_left_out.mp4",
        "timeline.json",
        "report.md",
        "plan.json",
    ):
        assert (v / name).is_file(), name
    assert len(list((ws / "projects" / "trip" / "labels").glob("*.mov"))) == 3


def test_fcpxml_matches_timeline(built):
    ws, _ = built
    v = ws / "projects" / "trip" / "out" / "v1"
    x = read(v / "Trip_Day_1.fcpxml")
    st = json.loads((v / "timeline.json").read_text())
    rate = Fraction(st["fps"])
    assert x["frame"] == 1 / rate
    assert float(x["sequence_duration"]) == pytest.approx(st["duration"], abs=1e-3)
    spine = [p for p in x["placed"] if p.lane == 0]
    assert len(spine) == len(st["elements"])
    for p, e in zip(spine, st["elements"]):
        assert float(p.tl_start) == pytest.approx(e["at"], abs=1e-3)
        assert float(p.duration) == pytest.approx(e["dur"], abs=1e-3)
        if not e.get("black"):
            assert float(p.src_in) == pytest.approx(e["src_in"], abs=1e-3)  # timecode offset handled
            assert (p.tl_start / x["frame"]).denominator == 1  # on the frame grid
    labels = [p for p in x["placed"] if p.lane >= 1]
    for p, lb in zip(sorted(labels, key=lambda p: p.tl_start), sorted(st["labels"], key=lambda lb: lb["at"])):
        assert float(p.tl_start) == pytest.approx(lb["at"], abs=1e-3)
    music = [p for p in x["placed"] if p.lane < 0]
    assert len(music) == 1 and float(music[0].tl_start) == 0
    assert any("REVIEW" in m for _, m in x["markers"]) and any("CTA" in m for _, m in x["markers"])
    a_talk = next(a for a in x["assets"].values() if a.get("name") == "A_talk.mov")
    assert Fraction(a_talk.get("start").rstrip("s")) == Fraction(107892 * 1001, 30000)  # 01:00:00;00 DF


def test_fcpxml_dtd(built):
    dtd_path = os.environ.get("ROUGHCUT_FCPXML_DTD")
    if not dtd_path:
        pytest.skip("set ROUGHCUT_FCPXML_DTD to validate against Apple's DTD")
    from lxml import etree

    ws, _ = built
    dtd = etree.DTD(open(dtd_path))
    doc = etree.parse(str(ws / "projects" / "trip" / "out" / "v1" / "Trip_Day_1.fcpxml"))
    assert dtd.validate(doc), dtd.error_log.filter_from_errors()


def test_preview_is_frame_exact(built):
    ws, _ = built
    v = ws / "projects" / "trip" / "out" / "v1"
    st = json.loads((v / "timeline.json").read_text())
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-show_entries",
            "stream=codec_type,nb_read_frames,duration",
            "-of",
            "json",
            str(v / "Trip_Day_1_preview.mp4"),
        ],
        capture_output=True,
        text=True,
    ).stdout
    streams = {s["codec_type"]: s for s in json.loads(probe)["streams"]}
    frames = round(st["duration"] * float(Fraction(st["fps"])))
    assert int(streams["video"]["nb_read_frames"]) == frames
    assert float(streams["audio"]["duration"]) == pytest.approx(st["duration"], abs=0.03)


def test_where_and_frames(built):
    _, out = built
    assert "item 7" in out["where"] and "C002" in out["where"] and "stinky tofu" in out["where"]
    assert "cuts_01.jpg" in out["frames"]


def test_frames_at_takes_the_times_where_takes_and_keeps_the_cut_sheets(built):
    """`--at 0:02` was "could not convert string to float", and any `--at` run deleted every
    cuts_NN.jpg sheet and reused the name for its own."""
    ws, _ = built
    qa = ws / "projects" / "trip" / "out" / "v1" / "qa"
    cuts = sorted(p.name for p in qa.glob("cuts_*.jpg"))
    assert cuts
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        run = lambda *a: CliRunner().invoke(main, list(a))  # noqa: E731
        res = run("frames", "trip", "--at", "0:02, 3.5,00:00:04:00")
        assert res.exit_code == 0 and "at_01.jpg" in res.output, res.output
        assert sorted(p.name for p in qa.glob("cuts_*.jpg")) == cuts and (qa / "at_01.jpg").is_file()
        res = run("frames", "trip", "--labels")
        assert res.exit_code == 0 and (qa / "labels_01.jpg").is_file(), res.output
        assert sorted(p.name for p in qa.glob("cuts_*.jpg")) == cuts and (qa / "at_01.jpg").is_file()
        res = run("frames", "trip", "--at", "soon")
        assert res.exit_code == 1 and "Traceback" not in res.output and "soon" in res.output
        for cmd in (("frames", "trip", "--at", "59:00"), ("where", "trip", "59:00")):
            res = run(*cmd)
            assert res.exit_code == 1 and "past the end of the edit" in res.output, res.output
    finally:
        os.chdir(cwd)


def test_report(built):
    ws, out = built
    rep = (ws / "projects" / "trip" / "out" / "v1" / "report.md").read_text()
    assert "Import into DaVinci Resolve" in rep and "REVIEW: too loud?" in rep
    assert "portrait clips" in rep and "Not used" in rep


def test_the_notes_are_written_as_a_marker_edl_beside_the_timeline(built):
    """Resolve drops the markers of an FCPXML. Every note in report.md is in the EDL at the same
    timecode, and report.md says how to import it."""
    import re

    ws, out = built
    folder = ws / "projects" / "trip" / "out" / "v1"
    edl = (folder / "Trip_Day_1_markers.edl").read_bytes().decode("utf-8")
    rep = (folder / "report.md").read_text()
    assert "Timeline Markers from" in rep and "`Trip_Day_1_markers.edl`" in rep
    listed = re.findall(r"^- (\d\d:\d\d:\d\d:\d\d) (.+)$", rep.split("## Markers")[1].split("\n## ")[0], re.M)
    assert listed and any(note == "REVIEW: too loud?" for _, note in listed)
    events = re.findall(
        r"^\d{3} 001 V C (\S+) \S+ (\S+) \S+\r\n(.*?) \|C:ResolveColor(\w+) \|M:(\w+) \|D:1\r\n", edl, re.M
    )
    assert [(rec, note) for _src, rec, note, _c, _m in events] == sorted(listed)
    assert ("Red", "REVIEW") in {(c, m) for *_x, c, m in events}


def test_rebuild_never_overwrites(built):
    ws, _ = built
    from roughcut.config import Workspace
    from roughcut.pipeline import build
    from roughcut.project import Project

    proj = Project.load(Workspace.load(ws), "trip")
    outs = build(proj, preview=False, reel=False)
    assert outs["fcpxml"].parent.name == "v2"
    assert (ws / "projects" / "trip" / "out" / "v1" / "Trip_Day_1.fcpxml").is_file()


def test_style_reference_from_file(footage, tmp_path):
    """A synthetic 'reference vlog' with 1 s teaser cuts, punch-ins and black beats."""
    from roughcut.config import Workspace
    from roughcut.style import add_reference, build_profile

    ref = tmp_path / "ref.mp4"
    parts = []
    scene = "mandelbrot=s=640x360:r=30:start_scale=2.5:end_scale=2.49"  # static picture
    srcs = ["testsrc2=s=640x360:r=30", "smptehdbars=s=640x360:r=30", "rgbtestsrc=s=640x360:r=30"]
    for k in range(6):
        parts.append((srcs[k % 3], 1.0, 1.0))
    parts.append(("color=black:s=640x360:r=30", 0.7, 1.0))
    for k in range(6):
        parts.append((scene, 2.5, 1.15 if k % 2 else 1.0))
    files = []
    for i, (src, d, sc) in enumerate(parts):
        f = tmp_path / f"p{i}.mp4"
        vf = f"scale={int(640 * sc)}:{int(360 * sc)},crop=640:360" if sc != 1.0 else "null"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                src,
                "-t",
                str(d),
                "-vf",
                vf,
                "-pix_fmt",
                "yuv420p",
                str(f),
            ],
            check=True,
        )
        files.append(f)
    (tmp_path / "l.txt").write_text("\n".join(f"file '{f}'" for f in files))
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(tmp_path / "l.txt"),
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=a=0.05",
            "-shortest",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "libx264",
            "-crf",
            "26",
            str(ref),
        ],
        check=True,
    )
    ws = Workspace.init(tmp_path / "ws")
    d = add_reference(ws, str(ref), "synthetic")
    m = json.loads((d / "metrics.json").read_text())
    assert m["metrics"]["pacing.share_under_1_5s"] == pytest.approx(50.0, abs=10)
    assert len(m["black_beats"]) == 1
    assert len(m["punch_ins"]) >= 4
    assert m["metrics"]["punch.scale"] == pytest.approx(1.15, abs=0.04)
    assert list((d / "sheets").glob("opening_*.jpg"))
    prof = build_profile(ws)
    assert prof["targets"]["pacing.median_shot"] > 0


def test_left_out_reel_is_exact_and_needs_no_ffmpeg_text_filter(built):
    """The reel's labels are drawn with Pillow: Homebrew's ffmpeg has no drawtext filter."""
    import roughcut.deliver as deliver

    src = Path(deliver.__file__).read_text()
    assert "drawtext" not in src
    ws, _ = built
    reel = ws / "projects" / "trip" / "out" / "v1" / "Trip_Day_1_left_out.mp4"
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(reel)],
        capture_output=True,
        text=True,
    ).stdout
    d = {s["codec_type"]: float(s["duration"]) for s in json.loads(probe)["streams"]}
    assert d["video"] == pytest.approx(d["audio"], abs=0.05)
