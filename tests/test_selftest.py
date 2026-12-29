"""`roughcut selftest`: a small import-check timeline with cuts at known frames and a checklist."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut.cli import main
from roughcut.project import Source
from roughcut.selftest import make_plan, pick_clips

from .conftest import media_info
from .fcpxml_reader import read

R5994 = Fraction(60000, 1001)


def _src(sid, rate="30000/1001", timecode=None, duration=20.0):
    info = media_info(duration=duration, rate=rate, path=f"/x/{sid}.mov")
    info.timecode = timecode
    return Source(id=sid, path=info.path, info=info)


def test_picks_the_clip_with_timecode_and_5994_first():
    plain, tc, fast, both = (
        _src("a"),
        _src("b", timecode="01:00:00;00"),
        _src("c", "60000/1001"),
        _src("d", "60000/1001", "01:00:00;00"),
    )
    assert [s.id for s in pick_clips([plain, tc, fast, both])] == ["d"]
    assert [s.id for s in pick_clips([plain, tc, fast])] == ["b", "c"]  # second clip adds 59.94
    assert [s.id for s in pick_clips([plain])] == ["a"]
    with pytest.raises(ValueError):
        pick_clips([_src("short", duration=2.0)])


def test_plan_edges_sit_on_whole_source_frames():
    src = _src("C001", "60000/1001", "01:00:00;00", duration=43.2853)
    plan = make_plan([src])
    for it in plan["items"]:
        if "clip" in it:
            for edge in (it["in"], it["out"]):
                assert abs(edge * float(R5994) - round(edge * float(R5994))) < 1e-6
    assert [it.get("why", "")[:1] for it in plan["items"]] == ["1", "2", "3", "4", "5"]
    assert plan["items"][2]["volume_db"] == "mute" and plan["items"][3] == {"black": 1.0, "why": "4 black gap"}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_selftest_end_to_end_on_a_5994_clip_with_timecode(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    clip = footage / "cam.mov"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=640x360:r=60000/1001:d=12",
            "-f",
            "lavfi",
            "-i",
            "sine=f=300:d=12",
            "-timecode",
            "10:00:00;30",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(clip),
        ],
        check=True,
    )
    ws = tmp_path / "ws"
    ws.mkdir()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(ws)
        try:
            res = CliRunner().invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    rc("init", ".")
    rc("selftest", str(footage))
    out = ws / "projects" / "selftest" / "out" / "v1"
    report = (out / "report.md").read_text()
    x = read(out / "RoughCut_selftest.fcpxml")
    spine = [p for p in x["placed"] if p.lane == 0]
    frame = x["frame"]
    assert frame == 1 / R5994 and float(x["sequence_duration"]) < 12  # small enough to check in two minutes

    clips = [p for p in spine if p.ref]
    assert len(clips) == 4 and len([p for p in spine if not p.ref]) == 1  # 4 cuts + 1 black gap
    assert [p.scale for p in clips] == [1.0, 1.25, 1.0, 1.0]
    assert clips[2].volume == "-96.0dB" and clips[0].volume != "-96.0dB"
    gap = next(p for p in spine if not p.ref)
    assert gap.duration == 60 * frame

    # Every cut starts on a whole source frame, and the checklist names that frame and its timecode.
    listed = [int(n) for n in re.findall(r"frame (\d+) \(last frame shown", report)]
    in_frames = [p.src_in / frame for p in clips]
    assert all(f.denominator == 1 for f in in_frames) and listed == [int(f) for f in in_frames]
    # Start TC 10:00:00;30 + 58 frames (8% of 12 s at 59.94) = 10:00:01;28.
    assert in_frames[0] == 58 and "source timecode **`10:00:01;28`**" in report
    assert "Start TC `10:00:00;30`" in report and "counts 30 frames per second" in report

    # Label and marker sit on the frames the checklist gives (0.5 s and 1.0 s after their cuts).
    label = next(p for p in x["placed"] if p.lane >= 1)
    assert label.tl_start == 30 * frame and "from `01:00:00:30`" in report
    ((mk_t, mk_note),) = x["markers"]
    assert mk_t == clips[1].tl_start + 60 * frame and mk_note == "SELFTEST marker"
    assert f"at `{_tc(int(mk_t / frame) + 216000)}`" in report

    stills = sorted((out / "frames").glob("*.jpg"))
    assert len(stills) == 4 and (out / "RoughCut_selftest_preview.mp4").is_file()
    st = json.loads((out / "timeline.json").read_text())
    assert len(st["elements"]) == 5


def _tc(frames: int) -> str:
    from roughcut.timebase import frames_to_timecode

    return frames_to_timecode(frames, R5994)
