"""Before a big ingest: how much it will write, and a stop before anything is written if that would
leave too little free. The working copies are encoded to a quality, so their size is an estimate."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import cacheinfo, pipeline
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project

from .test_ingest_systemic import _clip

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
GB = 1_000_000_000
HOUR = 3600.0


def _run(ws: Path, *args):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, list(args))
    finally:
        os.chdir(cwd)


@pytest.fixture
def trip(tmp_path, monkeypatch):
    """A workspace with three clips that the project believes are three hours long each, and an
    ingest that only records that it was started."""
    footage = tmp_path / "footage"
    footage.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        _clip(footage / name)
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _run(ws, "init", ".").exit_code == 0
    assert _run(ws, "new", "p", str(footage)).exit_code == 0
    pj = ws / "projects" / "p" / "project.json"
    data = json.loads(pj.read_text())
    for s in data["sources"]:
        s["info"]["duration"] = 3 * HOUR
    pj.write_text(json.dumps(data))
    started = []
    monkeypatch.setattr(pipeline, "refresh_probes", lambda proj: None)

    def fake_ingest(proj, **kw):
        started.append(kw)
        kw["stats"]["cached"] = len(proj.sources)
        return {}

    monkeypatch.setattr(pipeline, "ingest", fake_ingest)
    return ws, started


def _free(monkeypatch, gb: float) -> None:
    monkeypatch.setattr(cacheinfo, "free_bytes", lambda path: int(gb * GB))


def _project(ws: Path) -> Project:
    return Project.load(Workspace.find(ws), "p")


def _files(ws: Path) -> list[str]:
    return sorted(str(p.relative_to(ws)) for p in (ws / ".cache").rglob("*"))


def test_the_estimate_is_the_seconds_of_footage_times_a_rate(trip):
    ws, _ = trip
    est = cacheinfo.ingest_size(_project(ws))
    assert est.clips == 3 and not est.measured
    assert est.proxies == 3 * round(cacheinfo.PROXY_RATE_540 * 3 * HOUR)
    assert est.sound == 3 * round(cacheinfo.SOUND_RATE * 3 * HOUR)  # 16 kHz, one channel, 16 bits: exact
    assert cacheinfo.ingest_size(_project(ws), proxy=False).proxies == 0
    assert _files(ws) == []  # asking must not make a folder


def test_a_bigger_working_copy_is_estimated_bigger(trip):
    ws, _ = trip
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text() + "\nproxy_height = 1080\n")
    assert cacheinfo.ingest_size(_project(ws)).proxies == 3 * round(4 * cacheinfo.PROXY_RATE_540 * 3 * HOUR)


def _cached(ws: Path, key: str, seconds: float, proxy_bytes: int, height: int = 540) -> None:
    d = ws / ".cache" / key
    d.mkdir(parents=True)
    (d / "proxy.mp4").write_bytes(b"\0" * proxy_bytes)
    (d / "proxy.json").write_text(json.dumps({"height": height}))
    (d / "analysis.json").write_text(json.dumps({"duration": seconds}))


def test_the_rate_is_learned_from_the_working_copies_already_in_the_workspace(trip):
    """Ten minutes of the user's own footage say more than a built-in figure. Copies of another
    height do not count, and less than ten minutes is too little to go by."""
    ws, _ = trip
    w = Workspace.find(ws)
    _cached(ws, "aaaaaaaaaaaaaaaa", 200.0, 40_000)
    _cached(ws, "bbbbbbbbbbbbbbbb", 5000.0, 9_000_000, height=720)
    assert cacheinfo.proxy_rate(w, 540) == (cacheinfo.PROXY_RATE_540, False)
    _cached(ws, "cccccccccccccccc", 400.0, 80_000)
    assert cacheinfo.proxy_rate(w, 540) == (200.0, True)  # 120 000 bytes for 600 s
    est = cacheinfo.ingest_size(_project(ws))
    assert est.measured and est.proxies == 3 * round(200.0 * 3 * HOUR)


def test_a_clip_that_has_its_working_copy_and_sound_adds_nothing(trip):
    ws, _ = trip
    proj = _project(ws)
    first = proj.sources[0]
    d = ws / ".cache" / first.key
    d.mkdir(parents=True)
    (d / "proxy.mp4").write_bytes(b"\0" * 1000)
    (d / "proxy.json").write_text(json.dumps({"height": 540}))
    (d / "audio16k.wav").write_bytes(b"\0" * 500)
    est = cacheinfo.ingest_size(proj)
    assert est.clips == 2 and est.sound == 2 * round(cacheinfo.SOUND_RATE * 3 * HOUR)
    # Made again, a file replaces the old one: only the difference is new.
    again = cacheinfo.ingest_size(proj, force=True)
    assert again.clips == 3
    assert again.proxies == 3 * round(cacheinfo.PROXY_RATE_540 * 3 * HOUR) - 1000
    assert again.sound == 3 * round(cacheinfo.SOUND_RATE * 3 * HOUR) - 500


def test_a_big_ingest_says_what_it_writes_and_goes_ahead_when_there_is_room(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 45)
    res = _run(ws, "ingest", "p")
    assert res.exit_code == 0, res.output
    assert "this ingest writes about 10.8 GB to the workspace's disk" in res.output
    assert "540p working copies of 3 clips (9.7 GB) and sound for analysis (1.0 GB)" in res.output
    assert "Free now: 45.0 GB; after: about 34.2 GB." in res.output
    assert "a first guess, on the high side" in res.output
    assert len(started) == 1


def test_it_stops_before_it_starts_when_less_than_10_gb_would_be_left(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 18)
    res = _run(ws, "ingest", "p")
    assert res.exit_code == 1
    assert (
        "That would leave about 7.2 GB free, less than the 10 GB kept free (`min_free_gb` in roughcut.toml)"
        in res.output
    )
    assert "Nothing was started" in res.output and started == [] and _files(ws) == []
    for way in (
        "roughcut clean --cache",
        "--no-proxy to make no working copies (9.7 GB less",
        "--low-disk to go ahead anyway",
    ):
        assert way in res.output


def test_low_disk_goes_ahead_and_says_so(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 18)
    res = _run(ws, "ingest", "p", "--low-disk")
    assert res.exit_code == 0 and len(started) == 1
    assert "going ahead with less than 10 GB left free (--low-disk)" in res.output


def test_without_working_copies_the_same_ingest_fits(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 18)
    res = _run(ws, "ingest", "p", "--no-proxy")
    assert res.exit_code == 0 and len(started) == 1
    assert "this ingest writes about 1.0 GB" in res.output and "working copies of" not in res.output


def test_when_it_does_not_fit_at_all_low_disk_does_not_help(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 6)
    res = _run(ws, "ingest", "p", "--low-disk")
    assert res.exit_code == 1 and started == []
    assert "There is not room for it: about 10.8 GB to write, 6.0 GB free" in res.output
    assert "--low-disk to go ahead" not in res.output and "--no-proxy" in res.output


def test_the_free_space_to_keep_is_a_setting_and_0_turns_the_stop_off(trip, monkeypatch):
    ws, started = trip
    _free(monkeypatch, 18)
    toml = ws / "roughcut.toml"
    base = toml.read_text()
    toml.write_text(base + "\nmin_free_gb = 5\n")
    assert _run(ws, "ingest", "p").exit_code == 0
    toml.write_text(base + "\nmin_free_gb = 0\n")
    _free(monkeypatch, 11)
    assert _run(ws, "ingest", "p").exit_code == 0 and len(started) == 2
    toml.write_text(base + "\nmin_free_gb = -1\n")
    assert "min_free_gb" in _run(ws, "ingest", "p").output


def test_a_small_ingest_says_nothing_and_is_never_stopped(tmp_path, monkeypatch):
    """Under 1 GB is not a big ingest: no line, and no stop even on a nearly full disk (a disk that
    really fills up is reported by the ingest itself)."""
    footage = tmp_path / "footage"
    footage.mkdir()
    _clip(footage / "a.mp4")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _run(ws, "init", ".").exit_code == 0
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    assert _run(ws, "new", "p", str(footage)).exit_code == 0
    _free(monkeypatch, 0.5)
    res = _run(ws, "ingest", "p")
    assert res.exit_code == 0, res.output
    assert "this ingest writes" not in res.output and "1 analysed" in res.output


def test_free_space_is_read_from_the_disk_that_will_hold_the_cache(tmp_path):
    assert cacheinfo.free_bytes(tmp_path / "not" / "there" / "yet") == shutil.disk_usage(tmp_path).free


def test_footage_that_is_away_is_not_counted_and_its_own_message_comes_first(tmp_path, monkeypatch):
    """With the drive disconnected there is nothing to write: no estimate, no stop for disk space,
    and the sentence about the footage is what the user reads."""
    footage = tmp_path / "footage"
    footage.mkdir()
    _clip(footage / "a.mp4")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _run(ws, "init", ".").exit_code == 0
    assert _run(ws, "new", "p", str(footage)).exit_code == 0
    pj = ws / "projects" / "p" / "project.json"
    data = json.loads(pj.read_text())
    data["sources"][0]["info"]["duration"] = 9 * HOUR
    pj.write_text(json.dumps(data))
    footage.rename(tmp_path / "moved")
    _free(monkeypatch, 5)
    assert cacheinfo.ingest_size(_project(ws)).total == 0
    res = _run(ws, "ingest", "p")
    assert "this ingest writes" not in res.output and "kept free" not in res.output
    assert "footage" in res.output and "is not there" in res.output
