"""Scenes from capture time and GPS: clips shot in one place at one time."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import media, scenes
from roughcut.cli import main
from roughcut.config import Settings, Workspace
from roughcut.project import Project, Source

from .conftest import media_info

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
SHIBUYA = [35.6595, 139.7005]
HARAJUKU = [35.6702, 139.7027]  # 1.2 km north
TOKYO_STATION = [35.6812, 139.7671]
T0 = datetime(2024, 11, 1, 1, 0, tzinfo=timezone.utc)


def src(n: int, minutes: float | None, gps=None, seconds: float = 30.0) -> Source:
    info = media_info(duration=seconds, path=f"/x/clip{n:02d}.mp4")
    info.creation_time = None if minutes is None else (T0 + timedelta(minutes=minutes)).isoformat()
    info.gps = [] if gps is None else list(gps)
    return Source(id=f"C{n:03d}", path=info.path, info=info)


def ids(found) -> list[list[str]]:
    return [[s.id for s in sc.clips] for sc in found]


# ------------------------------------------------------------------------------ reading positions


@pytest.mark.parametrize(
    "text,want",
    [
        ("+35.6595+139.7005+040.000/", [35.6595, 139.7005]),  # iPhone, with altitude
        ("+35.6595+139.7005/", [35.6595, 139.7005]),  # DJI, Android
        ("-33.8688+151.2093/", [-33.8688, 151.2093]),
        ("+40.7128-074.0060+010.0/", [40.7128, -74.006]),
        ("+3539.57+13942.03/", [35.6595, 139.7005]),  # degrees and minutes
        ("+353934.2+1394201.8/", [35.6595, 139.7005]),  # degrees, minutes, seconds
        ("+35.6595+139.7005+040.000CRSWGS_84/", [35.6595, 139.7005]),
        ("+35.6595+139.7005", [35.6595, 139.7005]),  # no trailing slash
        ("+00.0000+000.0000/", None),  # no fix
        ("+91.0000+000.0000/", None),
        ("+35.6595+181.0000/", None),  # not on Earth
        ("Tokyo", None),
        ("", None),
        (None, None),
        ("35.6595,139.7005", None),
    ],
)
def test_iso6709_positions(text, want):
    got = media.parse_iso6709(text)
    assert got == (None if want is None else pytest.approx(want, abs=1e-4))


def test_the_position_is_found_under_any_cameras_tag_name():
    find = media.gps_from_tags
    assert find({"tags": {"com.apple.quicktime.location.ISO6709": "+35.6595+139.7005+040.000/"}}, []) == SHIBUYA
    assert find({"tags": {"location": "+35.6595+139.7005/", "location-eng": "+35.6595+139.7005/"}}, []) == SHIBUYA
    assert find({"tags": {"LOCATION": "+35.6595+139.7005/"}}, []) == SHIBUYA
    assert find({}, [{"tags": None}, {"tags": {"location": "+35.6595+139.7005/"}}]) == SHIBUYA
    assert find({"tags": {"location": "+00.0000+000.0000/", "encoder": "DJI OsmoPocket3"}}, [{}]) == []
    assert find({}, []) == []


def test_distance():
    assert scenes.metres(SHIBUYA, SHIBUYA) == 0
    assert scenes.metres(SHIBUYA, HARAJUKU) == pytest.approx(1206, abs=25)
    assert scenes.metres(TOKYO_STATION, SHIBUYA) == pytest.approx(6470, abs=100)
    assert scenes.metres([0, 179.9], [0, -179.9]) == pytest.approx(22239, abs=50)  # across the date line
    assert scenes.coords(SHIBUYA) == "35.66N 139.70E" and scenes.coords([-33.8688, -70.6693]) == "33.87S 70.67W"


# ------------------------------------------------------------------------------ grouping


def test_a_long_pause_starts_a_new_scene():
    found = scenes.cluster([src(1, 0), src(2, 3), src(3, 9), src(4, 60), src(5, 62), src(6, 60 * 26), src(7, 60 * 100)])
    assert ids(found) == [["C001", "C002", "C003"], ["C004", "C005"], ["C006"], ["C007"]]
    assert [sc.why for sc in found] == ["first clip", "50 min later", "25.0 h later", "3 days later"]
    assert all(sc.position is None for sc in found)
    assert found[0].placeholder == "Scene 1" and found[1].name == "Scene 2"
    assert found[0].start == T0 and found[0].end == T0 + timedelta(minutes=9, seconds=30)


def test_the_pause_is_measured_from_the_end_of_the_clip_before():
    long_take = src(1, 0, seconds=15 * 60)  # a 15 minute clip
    assert len(scenes.cluster([long_take, src(2, 30)])) == 1  # 15 min after it ended
    assert len(scenes.cluster([long_take, src(2, 36)])) == 2  # 21 min after it ended
    assert len(scenes.cluster([src(1, 0), src(2, 20.4)])) == 1 and len(scenes.cluster([src(1, 0), src(2, 21)])) == 2
    assert len(scenes.cluster([src(1, 0), src(2, 5)], gap_minutes=2)) == 2


def test_moving_starts_a_new_scene_even_minutes_apart():
    found = scenes.cluster([src(1, 0, SHIBUYA), src(2, 4, SHIBUYA), src(3, 12, HARAJUKU), src(4, 14, HARAJUKU)])
    assert ids(found) == [["C001", "C002"], ["C003", "C004"]]
    assert found[1].why == "1.2 km away" and found[1].position == pytest.approx(HARAJUKU)
    assert found[0].placeholder == "Scene 1, 35.66N 139.70E" and found[1].placeholder == "Scene 2, 35.67N 139.70E"
    # A few steps is not a move.
    nearby = [SHIBUYA[0] + 0.0009, SHIBUYA[1]]  # 100 m
    assert len(scenes.cluster([src(1, 0, SHIBUYA), src(2, 4, nearby)])) == 1
    assert len(scenes.cluster([src(1, 0, SHIBUYA), src(2, 4, nearby)], distance_m=50)) == 2


def test_coming_back_to_the_same_place_later_is_another_scene():
    found = scenes.cluster([src(1, 0, SHIBUYA), src(2, 180, SHIBUYA)])
    assert len(found) == 2 and found[1].why == "3.0 h later"


def test_clips_without_gps_follow_time_alone():
    found = scenes.cluster([src(1, 0, SHIBUYA), src(2, 3), src(3, 6, SHIBUYA), src(4, 10, TOKYO_STATION), src(5, 12)])
    assert ids(found) == [["C001", "C002", "C003"], ["C004", "C005"]]
    assert found[0].position == pytest.approx(SHIBUYA)  # the mean of the clips that have one
    none = scenes.cluster([src(1, 0), src(2, 3)])
    assert len(none) == 1 and none[0].position is None


def test_scenes_follow_capture_order_whatever_order_the_project_lists_clips_in():
    found = scenes.cluster([src(3, 70), src(1, 0), src(2, 2), src(4, 72)])
    assert ids(found) == [["C001", "C002"], ["C003", "C004"]]


def test_a_clip_with_no_readable_time_stays_with_the_clip_before_it():
    found = scenes.cluster([src(1, 0), src(2, None), src(3, 90), src(4, None)])
    assert ids(found) == [["C001", "C002"], ["C003", "C004"]]
    only = scenes.cluster([src(1, None), src(2, None)])
    assert ids(only) == [["C001", "C002"]] and only[0].start is None
    assert scenes.cluster([]) == []
    assert "time unknown" in scenes.lines(only)[2]


def test_the_scene_table():
    found = scenes.cluster([src(1, 0, SHIBUYA), src(2, 4, SHIBUYA), src(3, 90)])
    found[1].given_name = "Dinner"
    rows = scenes.lines(found)
    assert rows[0].startswith("| scene | name | when")
    assert (
        rows[2]
        == "| 1 | Scene 1, 35.66N 139.70E | 2024-11-01 01:00–01:04 UTC | C001–C002 (2 clips) | 1:00.0 | first clip |"
    )
    assert rows[3] == "| 2 | Dinner | 2024-11-01 02:30–02:30 UTC | C003 (1 clip) | 0:30.0 | 86 min later |"


# ------------------------------------------------------------------------------ names


@pytest.fixture
def project(tmp_path):
    ws = Workspace(root=tmp_path, settings=Settings())
    p = Project(name="t", root=tmp_path / "projects" / "t", workspace=ws)
    p.sources = [src(1, 0, SHIBUYA), src(2, 4, SHIBUYA), src(3, 90), src(4, 94)]
    return p


def test_a_name_stays_with_its_scene_when_footage_is_added(project):
    found = scenes.scenes_for(project)
    assert [sc.name for sc in found] == ["Scene 1, 35.66N 139.70E", "Scene 2"]
    scenes.save_name(project, found[1], "  Ramen under the tracks ")
    assert [sc.name for sc in scenes.scenes_for(project)] == ["Scene 1, 35.66N 139.70E", "Ramen under the tracks"]
    # More clips: a new scene in between, and a clip that joins the named scene at its start.
    project.sources += [src(5, 45, TOKYO_STATION), src(6, 88)]
    after = scenes.scenes_for(project)
    assert [sc.name for sc in after] == ["Scene 1, 35.66N 139.70E", "Scene 2, 35.68N 139.77E", "Ramen under the tracks"]
    assert [s.id for s in after[2].clips] == ["C006", "C003", "C004"]
    scenes.save_name(project, after[2], "Ramen")  # renaming replaces, never duplicates
    assert json.loads((project.root / "scenes.json").read_text()) == {"names": {"C006": "Ramen"}}
    scenes.save_name(project, scenes.scenes_for(project)[2], "")
    assert scenes.scenes_for(project)[2].name == "Scene 3"


def test_a_damaged_names_file_is_ignored(project):
    project.root.mkdir(parents=True)
    (project.root / "scenes.json").write_text("{ not json")
    assert [sc.given_name for sc in scenes.scenes_for(project)] == ["", ""]
    (project.root / "scenes.json").write_text('{"names": ["a list"]}')
    assert scenes.load_names(project) == {}


def test_projects_made_before_positions_were_read_get_them_once(project, monkeypatch):
    for s in project.sources:
        s.info.gps = None
    asked = []

    def read(path):
        asked.append(Path(path).name)
        return list(HARAJUKU) if "clip03" in str(path) else []

    monkeypatch.setattr(media, "read_gps", read)
    monkeypatch.setattr(Source, "missing", False, raising=False)
    found = scenes.scenes_for(project)
    assert sorted(asked) == ["clip01.mp4", "clip02.mp4", "clip03.mp4", "clip04.mp4"]
    assert found[1].position == pytest.approx(HARAJUKU)
    saved = json.loads(project.file.read_text())
    assert [s["info"]["gps"] for s in saved["sources"]] == [[], [], HARAJUKU, []]
    asked.clear()
    scenes.scenes_for(project)
    assert asked == []  # not asked again


# ------------------------------------------------------------------------------ real files


def shoot(path: Path, when: str, *meta: str, seconds: float = 3.0) -> bool:
    flags = ["-movflags", "use_metadata_tags"] if any("quicktime" in m for m in meta) else []
    args = [a for m in meta for a in ("-metadata", m)]
    return (
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=s=320x180:r=30:d={seconds}",
                "-f",
                "lavfi",
                "-i",
                f"sine=f=300:d={seconds}",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                "-metadata",
                f"creation_time={when}",
                *flags,
                *args,
                str(path),
            ],
            capture_output=True,
        ).returncode
        == 0
    )


@needs_ffmpeg
def test_positions_are_read_from_files_as_cameras_write_them(tmp_path):
    assert shoot(tmp_path / "dji.mp4", "2024-11-01T01:00:00Z", "location=+35.6595+139.7005/")
    assert shoot(
        tmp_path / "iphone.mov",
        "2024-11-01T01:05:00Z",
        "com.apple.quicktime.location.ISO6709=+35.6702+139.7027+035.000/",
    )
    assert shoot(tmp_path / "pocket.mp4", "2024-11-01T01:10:00Z")
    assert media.probe(tmp_path / "dji.mp4").gps == pytest.approx(SHIBUYA)
    assert media.probe(tmp_path / "iphone.mov").gps == pytest.approx(HARAJUKU)
    assert media.probe(tmp_path / "pocket.mp4").gps == []
    assert media.read_gps(tmp_path / "iphone.mov") == pytest.approx(HARAJUKU)
    assert media.read_gps(tmp_path / "missing.mov") == []
    assert media.probe(tmp_path / "dji.mp4").creation_time.startswith("2024-11-01T01:00:00")


def rc(ws: Path, *args, code: int = 0) -> str:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, [str(a) for a in args])
    finally:
        os.chdir(cwd)
    assert res.exit_code == code, res.output
    assert "Traceback" not in res.output
    return res.output


@needs_ffmpeg
def test_scenes_in_footage_md_the_draft_and_the_build(tmp_path):
    f = tmp_path / "footage"
    f.mkdir()
    assert shoot(f / "a1.mp4", "2024-11-01T01:00:00Z", "location=+35.6595+139.7005/")
    assert shoot(f / "a2.mp4", "2024-11-01T01:04:00Z", "location=+35.6596+139.7006/")
    assert shoot(f / "b1.mp4", "2024-11-01T01:12:00Z", "location=+35.6702+139.7027/")  # 8 minutes on, 1.2 km away
    assert shoot(f / "b2.mp4", "2024-11-01T01:15:00Z", "location=+35.6702+139.7027/")
    assert shoot(f / "c1.mp4", "2024-11-01T05:00:00Z")  # no GPS, hours later
    ws = tmp_path / "ws"
    ws.mkdir()
    rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    rc(ws, "new", "p", f)
    rc(ws, "ingest", "p", "--no-proxy")

    out = rc(ws, "scenes", "p")
    assert "| 1 | Scene 1, 35.66N 139.70E | 2024-11-01 01:00–01:04 UTC | C001–C002 (2 clips)" in out
    assert "| 2 | Scene 2, 35.67N 139.70E |" in out and "| 1.2 km away |" in out
    assert "| 3 | Scene 3 | 2024-11-01 05:00–05:00 UTC | C005 (1 clip) | 0:03.0 | 3.7 h later |" in out
    out = rc(ws, "scenes", "p", "--name", "2", "Harajuku")
    assert out.startswith("scene 2 is now: Harajuku") and "| 2 | Harajuku |" in out
    assert "There is no scene 9. p has scenes 1 to 3." in rc(ws, "scenes", "p", "--name", "9", "x", code=1)

    rc(ws, "pack", "p", "--no-sheets")
    md = (ws / "projects" / "p" / "analysis" / "footage.md").read_text()
    assert "## Scenes" in md and "GPS position on 4 of 5 clips" in md and "| 2 | Harajuku |" in md
    assert "· scene: Harajuku · 35.67N 139.70E" in md and "· scene: Scene 3\n" in md

    rc(ws, "draft", "p")
    plan = json.loads((ws / "projects" / "p" / "plan.json").read_text())
    assert [it["section"] for it in plan["items"]] == ["Scene 1, 35.66N 139.70E"] * 2 + ["Harajuku"] * 2 + ["Scene 3"]
    assert [(lb["text"], lb["at"]["clip"], lb["chapter"], lb["style"]) for lb in plan["labels"]] == [
        ("Scene 1, 35.66N 139.70E", "C001", True, "place"),
        ("Harajuku", "C003", True, "place"),
        ("Scene 3", "C005", True, "place"),
    ]
    # The draft takes the best second of each 3 s test clip. Use the clips whole, so the third scene
    # starts 12 s in: chapters closer than 10 s to the one before are dropped for YouTube.
    for it in plan["items"]:
        it["in"], it["out"] = 0.0, 3.0
    (ws / "projects" / "p" / "plan.json").write_text(json.dumps(plan))
    rc(ws, "build", "p", "--no-preview", "--no-reel")
    out_dir = ws / "projects" / "p" / "out" / "v1"
    xml = next(out_dir.glob("*.fcpxml")).read_text()
    assert "Harajuku" in xml and "Scene 3" in xml  # place labels on the timeline
    chapters = next(out_dir.glob("*chapters*")).read_text()
    assert chapters.startswith("0:00 Scene 1, 35.66N 139.70E") and "Scene 3" in chapters


@needs_ffmpeg
def test_one_scene_adds_no_labels_or_sections(tmp_path):
    f = tmp_path / "footage"
    f.mkdir()
    assert shoot(f / "a1.mp4", "2024-11-01T01:00:00Z") and shoot(f / "a2.mp4", "2024-11-01T01:04:00Z")
    ws = tmp_path / "ws"
    ws.mkdir()
    rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    rc(ws, "new", "p", f)
    rc(ws, "ingest", "p", "--no-proxy")
    rc(ws, "pack", "p", "--no-sheets")
    md = (ws / "projects" / "p" / "analysis" / "footage.md").read_text()
    assert "capture time only (no clip has a GPS position)" in md and "· scene:" not in md
    rc(ws, "draft", "p")
    plan = json.loads((ws / "projects" / "p" / "plan.json").read_text())
    assert plan["labels"] == [] and all("section" not in it for it in plan["items"])
