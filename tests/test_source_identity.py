"""One file is one source, however its path is spelled or reached."""
from __future__ import annotations

import os
import unicodedata
from pathlib import Path

import pytest

from roughcut import media, pipeline
from roughcut.config import Settings, Workspace
from roughcut.project import Project, source_key

from .conftest import media_info


def _case_insensitive(tmp: Path) -> bool:
    (tmp / "probe_case").write_text("x")
    return (tmp / "PROBE_CASE").exists()


def _clip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not really a video")
    return path


@pytest.fixture
def fake_probe(monkeypatch):
    """probe() without ffmpeg: the real path handling, made-up stream facts."""
    def probe(path: Path, need_video: bool = False):
        st = path.stat()
        info = media_info(path=str(media.canonical_path(path)))
        info.size, info.mtime = st.st_size, st.st_mtime
        return info
    monkeypatch.setattr(media, "probe", probe)


def _workspace(tmp: Path) -> Workspace:
    return Workspace(root=tmp / "ws", settings=Settings())


def test_overlapping_folders_and_links_give_each_file_once(tmp_path):
    clip = _clip(tmp_path / "footage" / "day1" / "a.mp4")
    (tmp_path / "link").symlink_to(tmp_path / "footage", target_is_directory=True)
    found = media.discover([tmp_path / "footage", tmp_path / "footage" / "day1", tmp_path / "link", clip])
    assert found == [media.canonical_path(clip)]


def test_differently_cased_paths_are_one_file(tmp_path):
    if not _case_insensitive(tmp_path):
        pytest.skip("needs a case-insensitive disk (macOS default)")
    clip = _clip(tmp_path / "Footage" / "Day1" / "DJI_0192.MP4")
    typed = tmp_path / "footage" / "day1" / "dji_0192.mp4"
    assert media.canonical_path(typed) == media.canonical_path(clip)
    assert media.canonical_path(typed).name == "DJI_0192.MP4"            # the spelling on disk wins
    assert media.discover([tmp_path / "Footage", tmp_path / "footage"]) == [media.canonical_path(clip)]


def test_unicode_forms_of_a_name_are_one_file(tmp_path):
    name = "café.mp4"
    nfc, nfd = unicodedata.normalize("NFC", name), unicodedata.normalize("NFD", name)
    _clip(tmp_path / "f" / nfc)
    if not (tmp_path / "f" / nfd).exists():
        pytest.skip("this disk treats NFC and NFD names as different files")
    assert media.canonical_path(tmp_path / "f" / nfd) == media.canonical_path(tmp_path / "f" / nfc)


def test_same_folder_typed_twice_adds_nothing(tmp_path, fake_probe):
    _clip(tmp_path / "Footage" / "a.mp4")
    _clip(tmp_path / "Footage" / "b.mp4")
    ws = _workspace(tmp_path)
    proj = pipeline.new_project(ws, "trip", [tmp_path / "Footage"])
    assert [s.id for s in proj.sources] == ["C001", "C002"]
    other = tmp_path / "footage" if _case_insensitive(tmp_path) else tmp_path / "Footage" / "." / ""
    (tmp_path / "again").symlink_to(tmp_path / "Footage", target_is_directory=True)
    for spelling in (other, tmp_path / "again", Path(os.path.relpath(tmp_path / "Footage"))):
        proj = pipeline.new_project(ws, "trip", [spelling])
        assert [s.id for s in proj.sources] == ["C001", "C002"], spelling
        assert len(proj.footage) == 1, spelling


def test_project_saved_with_another_spelling_does_not_double_up(tmp_path, fake_probe):
    """A project from before paths were canonical: its stored paths go through a link (or other
    case). Rescanning must recognise the files, keep their ids and cache keys, and add nothing."""
    real = tmp_path / "Footage"
    _clip(real / "a.mp4")
    (tmp_path / "old").symlink_to(real, target_is_directory=True)
    ws = _workspace(tmp_path)
    proj = Project(name="trip", root=ws.project_dir("trip"), workspace=ws, footage=[str(tmp_path / "old")])
    from roughcut.project import Source
    info = media_info(path=str(tmp_path / "old" / "a.mp4"))
    proj.sources.append(Source(id="C001", path=info.path, info=info))
    key = proj.sources[0].key
    proj.save()

    _clip(real / "b.mp4")
    proj = Project.load(ws, "trip")
    added = pipeline.add_sources(proj)
    assert [s.name for s in added] == ["b.mp4"]
    assert [(s.id, s.name) for s in proj.sources] == [("C001", "a.mp4"), ("C002", "b.mp4")]
    assert proj.sources[0].key == key


def test_cache_key_does_not_depend_on_how_the_path_was_typed(tmp_path, fake_probe):
    if not _case_insensitive(tmp_path):
        pytest.skip("needs a case-insensitive disk (macOS default)")
    _clip(tmp_path / "Footage" / "A.mp4")
    one = media.probe(tmp_path / "Footage" / "A.mp4")
    two = media.probe(tmp_path / "footage" / "a.mp4")
    assert source_key(one) == source_key(two)
