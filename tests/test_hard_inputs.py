"""Awkward footage either works or is left out with one clear line. Never a traceback, and one
bad file never takes the rest of the project down."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import media
from roughcut.cli import main
from roughcut.project import Project, Source
from roughcut.transcribe import join_words

from .conftest import media_info

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
V = "testsrc2=s=320x180:r=30"
X264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]


def ff(*args) -> bool:
    return subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], capture_output=True).returncode == 0


def tone(seconds: float, hz: int = 300) -> list[str]:
    return ["-f", "lavfi", "-i", f"sine=f={hz}:d={seconds}"]


def rc(ws: Path, *args) -> tuple[int, str]:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, [str(a) for a in args])
    finally:
        os.chdir(cwd)
    text = res.output
    assert "Traceback" not in text, text
    assert res.exception is None or isinstance(res.exception, SystemExit), repr(res.exception)
    return res.exit_code, text


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    w.mkdir()
    assert rc(w, "init", ".")[0] == 0
    toml = w / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    return w


def skips(caplog) -> list[str]:
    return sorted(r.getMessage() for r in caplog.records if r.getMessage().startswith("skipping "))


# ------------------------------------------------------------------ files that cannot be used


@needs_ffmpeg
def test_empty_truncated_audio_only_and_non_video_files_are_skipped_with_one_line_each(ws, tmp_path, caplog):
    f = tmp_path / "footage"
    f.mkdir()
    assert ff("-f", "lavfi", "-i", f"{V}:d=3", *tone(3), *X264, "-c:a", "aac", "-shortest", f / "good.mp4")
    (f / "zero.mp4").write_bytes(b"")
    whole = (f / "good.mp4").read_bytes()
    (f / "truncated.mp4").write_bytes(whole[: len(whole) // 3])
    (f / "notes.mov").write_text("this is a text file someone renamed\n" * 50)
    assert ff(*tone(3), "-c:a", "aac", "-vn", f / "audio_only.mp4")
    assert ff(*tone(3), f / "voice memo.wav")  # not a video extension: not looked at

    caplog.set_level(logging.WARNING)
    code, out = rc(ws, "new", "p", f)
    assert code == 0 and "p: 1 clips" in out and "good.mp4" in out
    assert skips(caplog) == [
        "skipping audio_only.mp4: no picture in it (audio only)",
        "skipping notes.mov: not a complete video file (the recording or copy was cut off, or it is not a video)",
        "skipping truncated.mp4: not a complete video file (the recording or copy was cut off, or it is not a video)",
        "skipping zero.mp4: empty file (0 bytes)",
    ]
    for step in ("ingest", "pack", "draft", "build"):
        code, out = rc(ws, step, "p")
        assert code == 0, out
    assert (ws / "projects" / "p" / "out" / "v1" / "p.fcpxml").is_file()


@needs_ffmpeg
def test_a_folder_with_nothing_usable_says_so_at_every_step(ws, tmp_path):
    f = tmp_path / "footage"
    f.mkdir()
    (f / "zero.mp4").write_bytes(b"")
    for step in (("new", "p", f), ("ingest", "p"), ("pack", "p"), ("draft", "p"), ("check", "p"), ("build", "p")):
        code, out = rc(ws, *step)
        assert code == 1
        lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("skipping zero.mp4: empty file")]
        assert len(lines) == 1 and lines[0].startswith("Error: Project p has no clips: no usable video was found in")
    # Footage added later is picked up.
    assert ff("-f", "lavfi", "-i", f"{V}:d=2", *X264, "-an", f / "late.mp4")
    code, out = rc(ws, "ingest", "p")
    assert code == 0 and "found 1 new clip(s): C001" in out


def test_probe_reasons_are_one_plain_line():
    why = media._why_unreadable
    assert why(
        "[mov,mp4,m4a,3gp,3g2,mj2 @ 0x86b064000] moov atom not found\n/x/a.mp4: Invalid data found when "
        "processing input\n"
    ).startswith("not a complete video file")
    assert why("/x/a.mp4: Invalid data found when processing input") == "not a media file ffmpeg can read"
    assert why("/x/a.mp4: Permission denied") == "no permission to read it"
    assert why("[matroska @ 0x1] something odd\n/x/a.mkv: End of file\n") == "End of file"
    assert why("") == "ffprobe could not read it"
    assert "\n" not in why("a\nb\n" + "x" * 500) and len(why("x" * 500)) <= 140


# ------------------------------------------------------------------ files that must simply work


@needs_ffmpeg
def test_silent_quiet_noisy_musical_portrait_and_hdr_clips_all_build(ws, tmp_path):
    f = tmp_path / "footage"
    f.mkdir()
    made = {}
    made["noaudio.mp4"] = ff("-f", "lavfi", "-i", f"{V}:d=3", *X264, "-an", f / "noaudio.mp4")
    made["nospeech.mp4"] = ff(
        "-f",
        "lavfi",
        "-i",
        f"{V}:d=3",
        "-f",
        "lavfi",
        "-i",
        "anoisesrc=c=pink:a=0.05:d=3",
        *X264,
        "-c:a",
        "aac",
        "-shortest",
        f / "nospeech.mp4",
    )
    made["silent.mp4"] = ff(
        "-f",
        "lavfi",
        "-i",
        f"{V}:d=3",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=stereo",
        *X264,
        "-c:a",
        "aac",
        "-t",
        "3",
        f / "silent.mp4",
    )  # digital silence
    made["wind.mp4"] = ff(
        "-f",
        "lavfi",
        "-i",
        f"{V}:d=3",
        "-f",
        "lavfi",
        "-i",
        "anoisesrc=c=brown:a=0.9:d=3",
        "-af",
        "lowpass=f=300,volume=4",
        *X264,
        "-c:a",
        "aac",
        "-shortest",
        f / "wind.mp4",
    )
    made["music.mp4"] = ff(
        "-f",
        "lavfi",
        "-i",
        f"{V}:d=3",
        *tone(3, 220),
        *tone(3, 277),
        *tone(3, 330),
        "-filter_complex",
        "[1:a][2:a][3:a]amix=inputs=3,tremolo=f=4:d=0.8[a]",
        "-map",
        "0:v",
        "-map",
        "[a]",
        *X264,
        "-c:a",
        "aac",
        "-shortest",
        f / "music.mp4",
    )
    assert all(made.values()), made
    # A phone held upright: landscape pixels plus a rotation flag (needs ffmpeg 6+ to write).
    rotated = ff("-display_rotation:v:0", "90", "-i", f / "nospeech.mp4", "-c", "copy", f / "rotated.mp4")
    # iPhone HDR: HEVC, 10 bit, HLG.
    hdr = ff(
        "-f",
        "lavfi",
        "-i",
        f"{V}:d=3",
        *tone(3),
        "-c:v",
        "libx265",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p10le",
        "-x265-params",
        "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
        "-tag:v",
        "hvc1",
        "-c:a",
        "aac",
        "-shortest",
        f / "hdr.mov",
    )

    for step in (("new", "p", f), ("ingest", "p"), ("pack", "p"), ("draft", "p")):
        code, out = rc(ws, *step)
        assert code == 0, out
    proj = ws / "projects" / "p"
    sources = {Path(s["path"]).name: s for s in json.loads((proj / "project.json").read_text())["sources"]}
    assert set(sources) == set(made) | ({"rotated.mp4"} if rotated else set()) | ({"hdr.mov"} if hdr else set())
    md = (proj / "analysis" / "footage.md").read_text()
    assert "NOT ANALYSED" not in md
    head = {
        name: next(ln for ln in md.split(f"## {s['id']} — {name}\n")[1].splitlines() if ln)
        for name, s in sources.items()
    }
    assert head["noaudio.mp4"].endswith("no audio") and "speech 0%" in head["noaudio.mp4"]
    assert "speech 0%" in head["silent.mp4"]
    if rotated:
        assert sources["rotated.mp4"]["info"]["width"] == 180 and sources["rotated.mp4"]["info"]["height"] == 320
        assert "180x320" in head["rotated.mp4"] and head["rotated.mp4"].endswith("portrait")
    if hdr:
        assert sources["hdr.mov"]["info"]["codec"] == "hevc" and head["hdr.mov"].endswith("HDR (HLG)")

    # Every clip in one edit, preview and left-out reel rendered.
    plan = {"title": "p", "items": [{"clip": s["id"], "in": 0.3, "out": 2.3} for s in sources.values()]}
    (proj / "plan.json").write_text(json.dumps(plan))
    code, out = rc(ws, "build", "p", "--preview", "--reel")
    assert code == 0, out
    v1 = proj / "out" / "v1"
    assert (v1 / "p_preview.mp4").stat().st_size > 10_000
    info = media.probe(v1 / "p_preview.mp4")
    assert info.duration == pytest.approx(2.0 * len(sources), abs=0.3) and info.has_audio
    report = (v1 / "report.md").read_text()
    assert ("HDR footage:" in report) == bool(hdr)


@needs_ffmpeg
def test_files_with_the_same_name_in_different_folders_stay_apart(ws, tmp_path):
    f = tmp_path / "footage"
    for day, pattern, secs in (("day1", "testsrc2", 2), ("day2", "testsrc", 3), ("day2/b cam", "smptebars", 4)):
        (f / day).mkdir(parents=True, exist_ok=True)
        assert ff(
            "-f",
            "lavfi",
            "-i",
            f"{pattern}=s=320x180:r=30:d={secs}",
            *tone(secs),
            *X264,
            "-c:a",
            "aac",
            "-shortest",
            f / day / "DJI_0001.mp4",
        )
    assert ff("-f", "lavfi", "-i", f"{V}:d=2", *X264, "-an", f / "other.mp4")
    code, out = rc(ws, "new", "p", f, "--order", "name")
    assert code == 0
    for shown in ("day1/DJI_0001.mp4", "day2/DJI_0001.mp4", "b cam/DJI_0001.mp4"):
        assert f"  {shown}\n" in out
    assert "  other.mp4\n" in out
    for step in ("ingest", "pack", "draft", "build"):
        code, out = rc(ws, step, "p")
        assert code == 0, out
    proj = ws / "projects" / "p"
    data = json.loads((proj / "project.json").read_text())
    same = [s for s in data["sources"] if s["path"].endswith("DJI_0001.mp4")]
    assert len(same) == 3 and len({s["id"] for s in same}) == 3
    assert sorted(round(s["info"]["duration"]) for s in same) == [2, 3, 4]  # each analysed as itself
    assert len({s["info"]["size"] for s in same}) == 3
    md = (proj / "analysis" / "footage.md").read_text()
    assert "— day1/DJI_0001.mp4\n" in md and "— b cam/DJI_0001.mp4\n" in md
    xml = (proj / "out" / "v1" / "p.fcpxml").read_text()
    assert xml.count('name="DJI_0001.mp4"') == 3 and 'day1/DJI_0001.mp4"' in xml  # plain names, three files


def test_names_get_only_as_much_folder_as_they_need(tmp_path):
    proj = Project(name="t", root=tmp_path, workspace=None)
    for i, p in enumerate(
        ["/trip/day1/cam/clip.mp4", "/trip/day2/cam/clip.mp4", "/trip/day2/CLIP.MP4", "/trip/solo.mp4"]
    ):
        proj.sources.append(Source(id=f"C00{i + 1}", path=p, info=media_info(path=p)))
    proj.name_sources()
    assert [s.name for s in proj.sources] == [
        "day1/cam/clip.mp4",
        "day2/cam/clip.mp4",
        "trip/day2/CLIP.MP4",
        "solo.mp4",
    ]
    assert [s.filename for s in proj.sources][:2] == ["clip.mp4", "clip.mp4"]
    proj.sources = proj.sources[:1]
    proj.name_sources()
    assert proj.sources[0].name == "clip.mp4"  # no longer shared: plain again


# ------------------------------------------------------------------ speech that is not English


def test_japanese_is_written_without_spaces_between_the_recognisers_pieces():
    assert join_words(["今日は", "渋", "谷", "に", "来", "ました。"]) == "今日は渋谷に来ました。"
    assert join_words(["So", "today", "we", "walk"]) == "So today we walk"
    assert join_words(["Shibuya", "は", "最高", "!", "Let's", "go"]) == "Shibuya は最高 ! Let's go"
    assert join_words(["สวัสดี", "ครับ"]) == "สวัสดีครับ"
    assert join_words([" a ", "", "  ", "b"]) == "a b" and join_words([]) == ""


@needs_ffmpeg
def test_japanese_speech_goes_through_to_footage_md_and_captions(ws, tmp_path):
    f = tmp_path / "footage"
    f.mkdir()
    assert ff("-f", "lavfi", "-i", f"{V}:d=6", *tone(6), *X264, "-c:a", "aac", "-shortest", f / "street.mp4")
    pieces = ["今日は", "渋", "谷", "に", "来", "ました。", "とても", "人", "が", "多", "い", "です。"]
    words = [
        {"word": p, "start": 0.5 + i * 0.4, "end": 0.85 + i * 0.4, "probability": 0.9} for i, p in enumerate(pieces)
    ]
    (f / "street.mp4.words.json").write_text(
        json.dumps(
            {
                "words": [[w["start"], w["end"], w["word"], 0.9] for w in words],
                "segments": [list(range(len(words)))],
                "language": "ja",
            }
        )
    )
    for step in (("new", "p", f), ("ingest", "p"), ("pack", "p", "--no-sheets")):
        code, out = rc(ws, *step)
        assert code == 0, out
    proj = ws / "projects" / "p"
    md = (proj / "analysis" / "footage.md").read_text()
    assert "今日は渋谷に来ました。とても人が多いです。" in md
    (proj / "plan.json").write_text(
        json.dumps({"items": [{"clip": "C001", "in": 0.2, "out": 5.6}], "captions": "spoken"})
    )
    code, out = rc(ws, "build", "p", "--no-preview", "--no-reel")
    assert code == 0, out
    srt = next((proj / "out" / "v1").glob("*.srt")).read_text()
    assert "渋谷" in srt and "渋 谷" not in srt
