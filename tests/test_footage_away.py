"""Footage on an external drive: when the drive is not connected, every command says so in one sentence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import media, status
from roughcut.build import BuildError
from roughcut.cli import main
from roughcut.project import Project

from .conftest import media_info

DRIVE = "/Volumes/RoughCut no such drive"  # nothing is mounted under this name, on any machine
ITEM = {"tighten": False, "snap": False, "in": 1.0, "out": 4.0}


def on_drive(fake, *ids: str, folder: str = "Trip") -> None:
    for s in fake.project.sources:
        if s.id in ids:
            s.path = f"{DRIVE}/{folder}/{s.id}.mov"
            s.missing = True


@pytest.mark.parametrize(
    "path,drive",
    [
        ("/Volumes/T7/Tokyo/a.mp4", ("T7", "/Volumes/T7")),
        ("/Volumes/My Drive/a.mp4", ("My Drive", "/Volumes/My Drive")),
        ("/media/sam/T7/a.mp4", ("T7", "/media/sam/T7")),
        ("/run/media/sam/T7/Tokyo/a.mp4", ("T7", "/run/media/sam/T7")),
        ("/mnt/footage/a.mp4", ("footage", "/mnt/footage")),
        ("/Users/sam/Movies/a.mp4", None),
        ("/Volumes", None),
    ],
)
def test_the_drive_a_path_is_on(path, drive):
    found = media.drive_of(Path(path))
    assert (found and (found[0], str(found[1]))) == drive


def test_a_drive_a_folder_and_a_single_file_are_told_apart(tmp_path):
    (tmp_path / "here").mkdir()
    (tmp_path / "here" / "a.mov").write_bytes(b"x")
    assert media.away(tmp_path / "here" / "a.mov") is None  # it is there
    assert media.away(tmp_path / "here" / "b.mov") is None  # only the file is gone: named on its own
    assert media.away(tmp_path / "trip" / "day 1" / "b.mov") == ("folder", tmp_path / "trip")
    assert media.away(Path(DRIVE) / "Trip" / "a.mov") == ("drive", Path(DRIVE))


def test_the_build_says_it_once_however_many_items_use_the_drive(fake):
    for sid in ("C001", "C002", "C003"):
        fake.add(sid, 10.0, [])
    on_drive(fake, "C001", "C002", "C003")
    with pytest.raises(BuildError) as e:
        fake.builder({"items": [{"clip": c, **ITEM} for c in ("C001", "C002", "C003", "C001")]}).build()
    assert e.value.errors == [
        f"the drive “RoughCut no such drive” is not connected: 3 of this project's 3 clips are on it ({DRIVE}/Trip). "
        "Connect it and run this again"
    ]


def test_a_file_missing_from_a_folder_that_is_there_is_still_named(fake, tmp_path):
    fake.add("C001", 10.0, [])
    fake.add("C002", 10.0, [])
    on_drive(fake, "C001")
    lone = fake.project.sources[1]
    lone.path, lone.missing = str(tmp_path / "C002.mov"), True
    with pytest.raises(BuildError) as e:
        fake.builder({"items": [{"clip": "C001", **ITEM}, {"clip": "C002", **ITEM}]}).build()
    assert len(e.value.errors) == 2 and "1 of this project's 2 clips are on it" in e.value.errors[0]
    assert e.value.errors[1] == f"item 2: C002 file is missing ({tmp_path / 'C002.mov'})"


def test_a_folder_that_was_moved(fake, tmp_path):
    fake.add("C001", 10.0, [])
    src = fake.project.sources[0]
    src.path, src.missing = str(tmp_path / "Tokyo" / "day1" / "C001.mov"), True
    assert fake.project.away_error() == (
        f"the footage folder {tmp_path / 'Tokyo'} is not there: 1 of this project's 1 clips are in it. "
        "If it was moved or renamed, put it back where it was and run this again"
    )


def test_two_folders_on_one_drive_are_one_sentence(fake):
    fake.add("C001", 10.0, [])
    fake.add("C002", 10.0, [])
    on_drive(fake, "C001", folder="Day 1")
    on_drive(fake, "C002", folder="Day 2")
    ((text, clips),) = fake.project.away()
    assert clips == {"C001", "C002"} and text.endswith(f"2 of this project's 2 clips are on it ({DRIVE}, in 2 folders)")


def test_status_names_the_drive_once_and_what_to_do(ready):
    proj = ready.project
    proj.plan_file.write_text(json.dumps({"items": [{"clip": "C001", **ITEM}]}))
    on_drive(ready, "C001")
    out = status.lines(proj)
    text = "\n".join(out)
    assert "analysed: 1 of 1" in text  # what was analysed is still known
    assert (
        f"footage: the drive “RoughCut no such drive” is not connected: 1 of this project's 1 clips are on it ({DRIVE}/Trip)"
        in out
    )
    assert "file not found" not in text and "problem(s)" not in text
    assert "plan.json: not checked while its footage is away" in out
    assert out[-1] == "next: connect the drive, then: roughcut status t"


def test_all_here_means_nothing_is_said(ready):
    assert ready.project.away() == [] and ready.project.away_error() is None
    assert not any(line.startswith("footage:") for line in status.lines(ready.project))


def workspace(tmp_path, monkeypatch) -> Path:
    ws = tmp_path / "ws"
    assert CliRunner().invoke(main, ["init", str(ws)]).exit_code == 0
    monkeypatch.chdir(ws)
    return ws


def stored_on_the_drive(ws: Path, name: str = "trip") -> None:
    """A project whose clips were on the drive when it was made."""
    root = ws / "projects" / name
    root.mkdir(parents=True)
    info = media_info(path=f"{DRIVE}/Trip/A.mov")
    (root / "project.json").write_text(
        json.dumps(
            {
                "name": name,
                "footage": [f"{DRIVE}/Trip"],
                "order": "name",
                "sources": [{"id": "C001", "path": info.path, "info": info.to_dict()}],
            }
        )
    )


@pytest.mark.parametrize(
    "command",
    [["ingest", "trip"], ["broll", "trip"], ["selftest", "--project", "trip"], ["new", "other", f"{DRIVE}/Trip"]],
)
def test_commands_that_need_the_files_say_the_drive_is_not_connected(tmp_path, monkeypatch, command):
    ws = workspace(tmp_path, monkeypatch)
    stored_on_the_drive(ws)
    res = CliRunner().invoke(main, command)
    assert res.exit_code != 0 and "Traceback" not in res.output
    assert "The drive “RoughCut no such drive” is not connected" in res.output, res.output
    assert "Connect it and run this again." in res.output
    assert not (ws / "projects" / "other").exists()  # nothing was made for footage that is not there


def test_a_project_loaded_without_its_drive_keeps_its_clips(tmp_path, monkeypatch):
    ws = workspace(tmp_path, monkeypatch)
    stored_on_the_drive(ws)
    from roughcut.config import Workspace

    proj = Project.load(Workspace.find(ws), "trip")
    assert [s.id for s in proj.sources] == ["C001"] and proj.sources[0].missing
    res = CliRunner().invoke(main, ["status", "trip"])
    assert res.exit_code == 0 and "next: connect the drive, then: roughcut status trip" in res.output, res.output
    assert (
        json.loads((ws / "projects" / "trip" / "project.json").read_text())["sources"][0]["path"]
        == f"{DRIVE}/Trip/A.mov"
    )
