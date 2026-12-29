"""Nothing outside what RoughCut owns is ever written, replaced or deleted. Each test is a case from
the audit in which it was."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from roughcut import media, pipeline, style
from roughcut.cli import main
from roughcut.config import Workspace
from roughcut.project import Project, Source
from roughcut.safety import own_file, own_folder, plain_name

from .conftest import media_info


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Workspace:
    w = Workspace.init(tmp_path / "ws")
    monkeypatch.chdir(w.root)
    return w


def cli(*args: str, ok: bool = True):
    r = CliRunner().invoke(main, [str(a) for a in args])
    assert (r.exit_code == 0) is ok, r.output
    assert "Traceback" not in r.output
    return r


def canary(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "keep.txt"
    f.write_text("mine")
    return f


def project(ws: Workspace, name: str = "trip", root: Path | None = None, clip: Path | None = None) -> Project:
    p = Project(name=name, root=root or ws.project_dir(name), workspace=ws)
    path = str(clip or ws.root / "a.mov")
    p.sources.append(Source(id="C001", path=path, info=media_info(path=path)))
    p.save()
    return p


@pytest.mark.parametrize(
    "bad", ["", " ", ".", "..", "../x", "a/b", "/abs", ".hidden", "a\nb", "a\\b", "a:b", "~", "~me", "x" * 300]
)
def test_a_name_is_one_plain_folder_name(bad):
    with pytest.raises(ValueError):
        plain_name(bad, "project name")


@pytest.mark.parametrize("good", ["tokyo", "Tokyo 2026", "東京", "año-1", "v1", "a.b"])
def test_ordinary_names_pass(good):
    assert plain_name(good, "project name") == good


def test_style_rm_only_removes_a_reference(ws, tmp_path):
    outside = canary(tmp_path / "photos")
    rules = canary(ws.taste_dir)
    for d in (ws.taste_dir / "refs" / "vlog", tmp_path / "photos"):
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text('{"name": "x"}')
    for bad in (tmp_path / "photos", "..", "../..", ".", ""):
        cli("style", "rm", bad, ok=False)
        cli("style", "weight", bad, "2", ok=False)
    assert outside.read_text() == rules.read_text() == "mine" and (ws.root / "roughcut.toml").is_file()
    cli("style", "rm", "vlog")
    assert not (ws.taste_dir / "refs" / "vlog").exists()


def test_skill_install_leaves_a_folder_that_is_not_the_skill(tmp_path):
    clone = canary(tmp_path / "code" / "roughcut")
    (clone.parent / "SKILL.md").write_text("even with one of these")
    assert "left alone" in cli("skill", "install", "--copy", "--dest", tmp_path / "code", ok=False).output
    assert clone.read_text() == "mine"
    # An earlier copy, and a link, are replaced.
    for flags in (["--copy"], ["--copy"], [], []):
        cli("skill", "install", *flags, "--dest", tmp_path / "skills")
    assert (tmp_path / "skills" / "roughcut" / "SKILL.md").is_file()


def test_clean_all_only_deletes_folders_roughcut_made(ws, tmp_path):
    disk = tmp_path / "bigdisk"
    footage = canary(disk / "footage 2025")
    if ws.cache_dir.is_dir():
        ws.cache_dir.rmdir()
    ws.cache_dir.symlink_to(disk, target_is_directory=True)
    mine = project(ws)
    nested = project(ws, "tokyo", root=ws.projects_dir / "trips" / "tokyo", clip=ws.root / "b.mov")
    used = [canary(disk / p.sources[0].key) for p in (mine, nested)]
    stale = canary(disk / ("0" * 16))
    cli("clean", "--all")
    assert footage.is_file() and all(u.is_file() for u in used)
    assert not stale.exists()


def test_clean_all_deletes_nothing_when_a_project_cannot_be_read(ws):
    keep = [canary(ws.cache_dir / d) for d in ("preview_segments", "0" * 16)]
    project(ws)
    (ws.projects_dir / "trip" / "project.json").write_text("{ broken")
    r = CliRunner().invoke(main, ["clean", "--all"])
    assert r.exit_code != 0 and all(k.is_file() for k in keep)


def test_a_path_is_not_a_project_name(ws, tmp_path):
    footage = canary(tmp_path / "footage").parent
    for bad in (footage, "../../escaped", "..", "", ".tokyo", "trips/tokyo", "~", "a:b", "two\nlines"):
        out = cli("new", bad, footage, ok=False).output
        assert "project name" in out and len(out.strip().splitlines()) == 1
    assert [p.name for p in footage.iterdir()] == ["keep.txt"]
    assert not (tmp_path / "escaped").exists() and not (ws.projects_dir / "project.json").exists()


def test_a_crafted_project_file_cannot_name_files_outside(ws):
    project(ws)
    f = ws.projects_dir / "trip" / "project.json"
    data = json.loads(f.read_text())
    f.write_text(json.dumps({**data, "name": "x\nexport PATH=/evil"}))
    assert Project.load(ws, "trip").name == "trip"
    data["sources"][0]["id"] = "../../../outside"
    f.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="not a clip id"):
        Project.load(ws, "trip")


def test_a_link_is_replaced_not_written_through(tmp_path):
    outside = canary(tmp_path / "home")
    link = tmp_path / "sheet.jpg"
    link.symlink_to(outside)
    own_file(link).write_text("new")
    assert outside.read_text() == "mine" and link.read_text() == "new"
    folder = tmp_path / "qa"
    folder.symlink_to(outside.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="link to another folder"):
        own_folder(folder)


def test_footage_md_is_not_written_through_a_link(ws, tmp_path):
    from roughcut.pack import pack

    rc = canary(tmp_path / "home")
    p = project(ws)
    p.sources[0].missing = True
    p.analysis_dir.mkdir(parents=True)
    (p.analysis_dir / "footage.md").symlink_to(rc)
    pack(p, sheets=False)
    assert rc.read_text() == "mine" and "Footage: trip" in (p.analysis_dir / "footage.md").read_text()


def test_yt_dlp_does_not_run_files_from_the_workspace(ws):
    pytest.importorskip("yt_dlp")
    (ws.root / "json.py").write_text("raise SystemExit('planted json.py was run')")
    cmd = style._ytdlp()
    assert cmd[0] == sys.executable  # RoughCut's own copy first
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([*cmd, "--version"], capture_output=True, text=True, cwd=ws.root, env=env)
    assert r.returncode == 0 and r.stdout[:2] == "20", r.stderr + r.stdout


def test_downloads_stay_in_the_reference_folder(tmp_path, monkeypatch):
    """yt-dlp expands %(...)s in the folder part of -o as well."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(out=cmd[cmd.index("-o") + 1], cwd=kw["cwd"])
        (Path(kw["cwd"]) / "video.mp4").write_text("v")

    monkeypatch.setattr(style, "_ytdlp", lambda: ["yt-dlp"])
    monkeypatch.setattr(media, "run", fake_run)
    d = tmp_path / "100%(title)s trips"
    d.mkdir()
    assert style._ytdlp_download("https://example.com/v", d) == d / "video.mp4"
    assert seen == {"out": "video.%(ext)s", "cwd": d}


def test_no_program_reads_the_terminal(monkeypatch):
    """A "q" typed while ffmpeg made a proxy stopped it early with exit 0, and the short proxy was kept."""
    r, w = os.pipe()
    os.write(w, b"q\n")
    os.close(w)
    old = os.dup(0)
    os.dup2(r, 0)
    try:
        out = media.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"])
    finally:
        os.dup2(old, 0)
    assert out.stdout.strip() == "''"
    import ast

    for f in Path(media.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("subprocess.run", "subprocess.Popen"):
                named = {k.arg for k in node.keywords}
                assert "stdin" in named or None in named, f"{f.name}:{node.lineno} lets the program read the terminal"


def test_process_does_not_replace_a_plan(ws, tmp_path):
    footage = canary(tmp_path / "footage").parent
    project(ws, "footage").plan_file.write_text('{"mine": 1}')
    assert "--force" in cli("process", footage, ok=False).output
    assert (ws.project_dir("footage") / "plan.json").read_text() == '{"mine": 1}'


def test_selftest_does_not_replace_a_project_of_that_name(ws, tmp_path, monkeypatch):
    from roughcut import selftest

    p = project(ws, "selftest")
    p.plan_file.write_text('{"title": "My film", "items": []}')
    monkeypatch.setattr(selftest, "pick_clips", lambda pool: list(p.sources))
    with pytest.raises(ValueError, match="project of yours"):
        selftest.run_selftest(ws, from_project="selftest")
    assert "My film" in p.plan_file.read_text()


@pytest.mark.parametrize("version", ["/abs/folder", "../v9", "v1"])
def test_build_version_is_a_new_plain_folder(ws, monkeypatch, version, tmp_path):
    p = project(ws)
    p.plan_file.write_text("{}")
    done = canary(p.out_dir / "v1")
    (p.out_dir / "v1" / "timeline.json").write_text("{}")
    monkeypatch.setattr(pipeline, "check", lambda *a: (None, {}, {}))
    with pytest.raises(ValueError, match="version|never overwritten"):
        pipeline.build(p, version=version)
    assert done.read_text() == "mine" and not (p.out_dir / "v1" / "plan.json").exists()


def test_the_workspaces_own_output_is_not_footage(ws):
    for rel in ("day1/a.mp4", "projects/trip/labels/l.mov", "taste/refs/vlog/video.mp4"):
        f = ws.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    own = [ws.projects_dir, ws.taste_dir, ws.cache_dir]
    assert [f.name for f in media.discover([ws.root], skip=own)] == ["a.mp4"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_not_a_clip(tmp_path):
    """Opening one waits for somebody to write to it, for ever: `ingest` stood still without a word."""
    os.mkfifo(tmp_path / "pipe.mp4")
    code = (
        "import sys; from pathlib import Path; from roughcut import media; print(media.discover([Path(sys.argv[1])]))"
    )
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=30)
    assert r.stdout.strip() == "[]", r.stderr
