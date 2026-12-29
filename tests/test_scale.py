"""A big project: ingest picks up where it stopped, new clips do not redo old ones, and the cache
can be sized."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import analyze, cacheinfo, media, shots
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def clip(path: Path, seconds: float = 2.0, pattern: str = "testsrc2") -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"{pattern}=s=320x180:r=30:d={seconds}",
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
            str(path),
        ],
        check=True,
    )


def rc(ws: Path, *args, catch: bool = False):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, [str(a) for a in args], catch_exceptions=catch)
    finally:
        os.chdir(cwd)


@pytest.fixture
def ws(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        clip(footage / name)
    w = tmp_path / "ws"
    w.mkdir()
    assert rc(w, "init", ".").exit_code == 0
    toml = w / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    assert rc(w, "new", "p", footage, "--order", "name").exit_code == 0
    return w


@pytest.fixture
def work(monkeypatch):
    """Count the expensive steps."""
    calls = {"proxy": [], "cuts": [], "audio": []}
    real_proxy, real_cuts, real_audio = media.make_proxy, shots.analyze_picture, media.extract_audio

    def proxy(src, *a, **k):
        calls["proxy"].append(Path(src).name)
        return real_proxy(src, *a, **k)

    def cuts(path, *a, **k):
        calls["cuts"].append(Path(path).parent.name)
        return real_cuts(path, *a, **k)

    def audio(src, *a, **k):
        calls["audio"].append(Path(src).name)
        return real_audio(src, *a, **k)

    monkeypatch.setattr(media, "make_proxy", proxy)
    monkeypatch.setattr(shots, "analyze_picture", cuts)
    monkeypatch.setattr(media, "extract_audio", audio)
    return calls


def test_a_second_ingest_does_no_work_and_says_so(ws, work):
    first = rc(ws, "ingest", "p")
    assert first.exit_code == 0 and "3 analysed, 0 already done, in " in first.output
    assert "work: " in first.output and "proxies" in first.output
    assert sorted(work["proxy"]) == ["a.mp4", "b.mp4", "c.mp4"] and len(work["cuts"]) == 3
    for v in work.values():
        v.clear()
    again = rc(ws, "ingest", "p")
    assert again.exit_code == 0 and "0 analysed, 3 already done, in " in again.output
    assert work == {"proxy": [], "cuts": [], "audio": []}


def test_ingest_stopped_with_ctrl_c_carries_on_where_it_was(ws, work, monkeypatch):
    """Ctrl-C while the second clip is being transcribed. By then the background thread has made
    proxies and found the cuts for clips that were never finished: none of that is done twice."""
    real = analyze.stage_transcript
    seen = []

    def stop_on_second(project, src, *a, **k):
        seen.append(src.id)
        if len(seen) == 2:
            raise KeyboardInterrupt
        return real(project, src, *a, **k)

    monkeypatch.setattr(analyze, "stage_transcript", stop_on_second)
    stopped = rc(ws, "ingest", "p", catch=True)
    assert stopped.exit_code != 0 and isinstance(stopped.exception, (KeyboardInterrupt, SystemExit))
    monkeypatch.setattr(analyze, "stage_transcript", real)

    proj = Project.load(Workspace.find(ws), "p")
    done = [s.id for s in proj.sources if (proj.cache_dir(s) / "analysis.json").is_file()]
    assert done == ["C001"]  # only the first clip was finished
    made_before = {k: list(v) for k, v in work.items()}
    assert "a.mp4" in made_before["proxy"]
    for v in work.values():
        v.clear()

    resumed = rc(ws, "ingest", "p")
    assert resumed.exit_code == 0, resumed.output
    assert "2 analysed, 1 already done" in resumed.output
    assert "a.mp4" not in work["proxy"] and "a.mp4" not in work["audio"]
    # Nothing that finished before the stop is made again: every proxy and every cut detection ran once.
    assert sorted(made_before["proxy"] + work["proxy"]) == ["a.mp4", "b.mp4", "c.mp4"]
    assert len(made_before["cuts"]) + len(work["cuts"]) == 3
    assert sorted(made_before["audio"] + work["audio"]) == ["a.mp4", "b.mp4", "c.mp4"]
    assert all((proj.cache_dir(s) / "analysis.json").is_file() for s in proj.sources)
    assert not list((ws / ".cache").rglob("*.part*"))  # no half-written files left behind


def test_cuts_found_before_the_stop_are_reused(ws, work):
    assert rc(ws, "ingest", "p").exit_code == 0
    proj = Project.load(Workspace.find(ws), "p")
    cache = proj.cache_dir(proj.sources[1])
    before = analyze.load_analysis(proj, proj.sources[1]).shots
    (cache / "analysis.json").unlink()  # as if the run stopped before this clip was finished
    for v in work.values():
        v.clear()
    out = rc(ws, "ingest", "p")
    assert out.exit_code == 0 and "1 analysed, 2 already done" in out.output
    assert work["cuts"] == [] and work["proxy"] == []
    assert analyze.load_analysis(proj, proj.sources[1]).shots == before
    # A changed cut threshold is a reason to look again.
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text() + "\ncut_threshold = 0.4\n")
    assert rc(ws, "ingest", "p").exit_code == 0
    assert len(work["cuts"]) == 3 and work["proxy"] == []


def test_new_clips_are_added_without_redoing_the_old_ones(ws, work, tmp_path):
    assert rc(ws, "ingest", "p").exit_code == 0
    for v in work.values():
        v.clear()
    clip(tmp_path / "footage" / "d_new.mp4", 3.0, "smptebars")
    (tmp_path / "footage" / "day2").mkdir()
    clip(tmp_path / "footage" / "day2" / "e_new.mp4", 2.5, "testsrc")
    out = rc(ws, "ingest", "p")
    assert out.exit_code == 0, out.output
    assert "found 2 new clip(s): C004, C005" in out.output and "2 analysed, 3 already done" in out.output
    assert sorted(work["proxy"]) == ["d_new.mp4", "e_new.mp4"] and len(work["cuts"]) == 2
    proj = Project.load(Workspace.find(ws), "p")
    assert [s.id for s in proj.sources] == ["C001", "C002", "C003", "C004", "C005"]  # old ids unchanged
    assert [Path(s.path).name for s in proj.sources][:3] == ["a.mp4", "b.mp4", "c.mp4"]


def test_clean_cache_sizes_the_cache_and_deletes_nothing(ws, tmp_path):
    assert rc(ws, "ingest", "p").exit_code == 0
    assert rc(ws, "draft", "p").exit_code == 0
    assert rc(ws, "build", "p", "--preview").exit_code == 0
    # A second project sharing one clip, and a file no project uses any more.
    assert rc(ws, "new", "q", tmp_path / "footage" / "a.mp4").exit_code == 0
    orphan = ws / ".cache" / "0123456789abcdef"
    orphan.mkdir()
    (orphan / "proxy.mp4").write_bytes(b"x" * 5000)
    before = sorted((str(p), p.stat().st_size) for p in (ws / ".cache").rglob("*") if p.is_file())

    rep = cacheinfo.report(Workspace.find(ws))
    on_disk = sum(size for _, size in before)
    assert rep.total == on_disk and sum(b for b, _ in rep.kinds.values()) == on_disk
    assert rep.kinds["proxies"][1] == 4 and rep.kinds["transcripts"][1] >= 0 if "transcripts" in rep.kinds else True
    assert rep.projects["p"][1] == 3 and rep.projects["q"][1] == 1
    assert rep.shared == rep.projects["q"][0] > 0
    assert rep.unused == (5000, 1) and rep.renders > 0

    out = rc(ws, "clean", "--cache")
    assert out.exit_code == 0
    text = out.output
    assert text.startswith("cache: ") and "by project:" in text and "  proxies" in text and "preview pieces" in text
    assert (
        "`roughcut clean` frees " in text
        and "`roughcut clean --all` also frees 5.0 kB: analysis of 1 file no project uses." in text
    )
    assert "counted more than once" in text
    assert sorted((str(p), p.stat().st_size) for p in (ws / ".cache").rglob("*") if p.is_file()) == before

    assert "freed" in rc(ws, "clean", "--all").output
    after = cacheinfo.report(Workspace.find(ws))
    assert after.renders == 0 and after.unused == (0, 0) and after.projects["p"][1] == 3
    assert "has nothing to free" in rc(ws, "clean", "--cache").output


def test_cache_report_on_an_empty_workspace(tmp_path):
    w = tmp_path / "ws"
    w.mkdir()
    assert rc(w, "init", ".").exit_code == 0
    out = rc(w, "clean", "--cache")
    assert out.exit_code == 0 and out.output.startswith("cache: empty")


@pytest.mark.parametrize(
    "n,text",
    [
        (0, "0 B"),
        (999, "999 B"),
        (5000, "5.0 kB"),
        (2_500_000, "2.5 MB"),
        (12_400_000_000, "12.4 GB"),
        (250_000_000_000, "250 GB"),
    ],
)
def test_sizes_read_naturally(n, text):
    assert cacheinfo.size(n) == text


# ------------------------------------------------------------------ rendering pieces in parallel


def test_pieces_are_rendered_several_at_a_time(tmp_path):
    import threading

    from roughcut import deliver

    together = threading.Barrier(3, timeout=10)  # passes only if three jobs are running at once

    def make(out: Path) -> None:
        together.wait()
        out.write_bytes(b"done")

    jobs = {tmp_path / f"{k}.mov": make for k in range(6)}
    deliver.render_segments(jobs, workers=3)
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{k}.mov" for k in range(6)]
    assert all(p.read_bytes() == b"done" for p in jobs)


def test_a_piece_that_fails_or_is_interrupted_leaves_nothing_behind(tmp_path):
    from roughcut import deliver

    def half_then_fail(out: Path) -> None:
        out.write_bytes(b"half a file")
        raise RuntimeError("ffmpeg failed (1): disk full")

    def fine(out: Path) -> None:
        out.write_bytes(b"whole")

    with pytest.raises(RuntimeError, match="disk full"):
        deliver.render_segments({tmp_path / "good.mov": fine, tmp_path / "bad.mov": half_then_fail}, workers=1)
    assert [p.name for p in tmp_path.iterdir()] == ["good.mov"]  # no bad.mov, no temporary file

    def interrupted(out: Path) -> None:
        out.write_bytes(b"half")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        deliver.render_segments({tmp_path / "x.mov": interrupted}, workers=2)
    assert [p.name for p in tmp_path.iterdir()] == ["good.mov"]
    deliver.render_segments({}, workers=4)  # nothing to do is fine


def test_worker_counts_and_piece_encoder(fake):
    from roughcut import deliver

    assert 2 <= deliver._workers(fake.project) <= 8
    fake.project.workspace.settings.render_workers = 3
    assert deliver._workers(fake.project) == 3
    assert deliver._piece_encoder("auto") == "libx264"
    assert deliver._piece_encoder("h264_videotoolbox") == "h264_videotoolbox"  # an explicit choice is kept


def test_a_second_build_renders_no_piece_again_and_a_changed_plan_only_the_changed_ones(ws, monkeypatch):
    import json

    from roughcut import deliver

    assert rc(ws, "ingest", "p").exit_code == 0
    proj = ws / "projects" / "p"
    plan = {"title": "p", "items": [{"clip": c, "in": 0.2, "out": 1.6} for c in ("C001", "C002", "C003")]}
    (proj / "plan.json").write_text(json.dumps(plan))
    counts = []
    real = deliver.render_segments

    def counting(jobs, workers):
        counts.append(len(jobs))
        return real(jobs, workers)

    monkeypatch.setattr(deliver, "render_segments", counting)
    assert rc(ws, "build", "p", "--preview", "--no-reel").exit_code == 0
    assert rc(ws, "build", "p", "--preview", "--no-reel").exit_code == 0
    plan["items"][1]["out"] = 1.2
    (proj / "plan.json").write_text(json.dumps(plan))
    assert rc(ws, "build", "p", "--preview", "--no-reel").exit_code == 0
    assert counts == [3, 0, 1]
    v1, v3 = media.probe(proj / "out" / "v1" / "p_preview.mp4"), media.probe(proj / "out" / "v3" / "p_preview.mp4")
    assert v1.duration == pytest.approx(4.2, abs=0.07) and v3.duration == pytest.approx(3.8, abs=0.07)
    assert not list((ws / ".cache").rglob("*.part*"))
