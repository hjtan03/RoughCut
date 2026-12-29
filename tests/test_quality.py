"""B-roll picture scoring: sharpness, shake, exposure, smoothness, and the best window in a shot."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner
from PIL import Image, ImageDraw

from roughcut import quality
from roughcut.cli import main

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
TWO_PI = "2*PI"
SHAKE_X = f"480+4*sin({TWO_PI}*4.3*t)+3*sin({TWO_PI}*6.1*t+1)"  # handheld: a few pixels, several times a second
SHAKE_Y = f"270+3*sin({TWO_PI}*5.2*t+2)"


@pytest.fixture(scope="module")
def texture(tmp_path_factory) -> Path:
    """A still scene with plenty of edges, all inside video range (nothing clipped or crushed)."""
    rng = np.random.default_rng(7)
    img = Image.new("L", (1600, 900), 120)
    draw = ImageDraw.Draw(img)
    for _ in range(900):
        x, y = int(rng.integers(0, 1600)), int(rng.integers(0, 900))
        w, h = int(rng.integers(8, 90)), int(rng.integers(8, 90))
        shade = int(rng.integers(45, 205))
        (draw.ellipse if rng.random() < 0.4 else draw.rectangle)([x, y, x + w, y + h], fill=shade)
    path = tmp_path_factory.mktemp("tex") / "scene.png"
    img.save(path)
    return path


def shoot(texture: Path, out: Path, seconds: float, x: str = "480", y: str = "270", then: str = "") -> Path:
    """Film the scene through a 640x360 window whose position is an expression of time."""
    vf = f"crop=640:360:x='{x}':y='{y}'" + (f",{then}" if then else "")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-loop",
            "1",
            "-framerate",
            "30",
            "-i",
            str(texture),
            "-t",
            str(seconds),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "14",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
    )
    return out


def whole(q: quality.Quality) -> quality.Score:
    return quality.score(q, 0.0, q.n / q.fps)


# ------------------------------------------------------------------------------ the four measurements


@needs_ffmpeg
def test_blur_lowers_sharpness_and_nothing_else(texture, tmp_path):
    crisp = whole(quality.measure(shoot(texture, tmp_path / "a.mp4", 3)))
    soft = whole(quality.measure(shoot(texture, tmp_path / "b.mp4", 3, then="gblur=sigma=0.7")))  # slightly out
    mush = whole(quality.measure(shoot(texture, tmp_path / "c.mp4", 3, then="gblur=sigma=2.5")))  # badly out
    assert crisp.sharp >= soft.sharp + 15 and soft.sharp >= mush.sharp + 15
    assert crisp.sharp >= 60 and mush.sharp <= 10
    for s in (crisp, soft, mush):
        assert s.steady >= 95 and s.smooth >= 95 and s.exposure >= 95 and not s.moving
    assert crisp.total > soft.total > mush.total


@needs_ffmpeg
def test_a_gimbal_pan_is_steady_and_a_handheld_shot_is_not(texture, tmp_path):
    still = whole(quality.measure(shoot(texture, tmp_path / "still.mp4", 4)))
    # 120 px/s is 4 px a frame: whole pixels, so the synthetic pan itself is perfectly even.
    pan_q = quality.measure(shoot(texture, tmp_path / "pan.mp4", 4, x="200+120*t"))
    pan = whole(pan_q)
    shaky = whole(quality.measure(shoot(texture, tmp_path / "shaky.mp4", 4, x=SHAKE_X, y=SHAKE_Y)))
    shaky_pan = whole(quality.measure(shoot(texture, tmp_path / "sp.mp4", 4, x=f"200+120*t+{SHAKE_X}-480", y=SHAKE_Y)))
    # The pan is measured for what it is: 120 px/s across a 640 px frame = 18.75% of the width a second.
    speed = np.median(np.hypot(pan_q.dx[2:], pan_q.dy[2:]))
    assert speed == pytest.approx(18.75, abs=1.0)
    assert still.steady >= 95 and not still.moving
    assert pan.steady >= 85 and pan.moving and pan.smooth >= 85
    assert shaky.steady <= 35 and shaky_pan.steady <= 35
    assert pan.total > shaky_pan.total + 20 and still.total > shaky.total + 20


@needs_ffmpeg
def test_a_pan_that_hunts_back_and_forth_is_less_smooth_than_an_even_one(texture, tmp_path):
    even = whole(quality.measure(shoot(texture, tmp_path / "even.mp4", 5, x="200+120*t")))
    hunting = whole(quality.measure(shoot(texture, tmp_path / "hunt.mp4", 5, x=f"480+60*sin({TWO_PI}*0.4*t)")))
    assert even.smooth >= 85 and hunting.smooth <= even.smooth - 25
    assert hunting.steady >= 60  # it is not shake: the movement is slow and deliberate


@needs_ffmpeg
def test_blown_and_crushed_areas_lower_exposure(texture, tmp_path):
    fine = whole(quality.measure(shoot(texture, tmp_path / "fine.mp4", 2)))
    sky = whole(
        quality.measure(shoot(texture, tmp_path / "sky.mp4", 2, then="drawbox=x=0:y=0:w=640:h=126:color=white:t=fill"))
    )
    night = whole(
        quality.measure(
            shoot(texture, tmp_path / "night.mp4", 2, then="drawbox=x=0:y=0:w=640:h=252:color=black:t=fill")
        )
    )
    assert fine.exposure >= 97
    assert 20 <= sky.exposure <= 40  # 35% of the frame is blown out
    assert night.exposure == 0  # 70% is black
    assert fine.total > sky.total > night.total


# ------------------------------------------------------------------------------ choosing a window


def made_up(
    seconds: float, shaky: list[tuple[float, float]] = (), soft: list[tuple[float, float]] = ()
) -> quality.Quality:
    n = int(seconds * quality.FPS)
    t = np.arange(n) / quality.FPS
    dx = np.zeros(n, np.float32)
    sharp = np.full(n, 300.0, np.float32)
    rng = np.random.default_rng(1)
    for a, b in shaky:
        m = (t >= a) & (t < b)
        dx[m] = rng.normal(0, 15, int(m.sum()))
    for a, b in soft:
        sharp[(t >= a) & (t < b)] = 12.0
    z = np.zeros(n, np.float32)
    return quality.Quality(quality.FPS, sharp, z, dx, z.copy(), np.ones(n, np.float32))


def test_the_best_window_is_the_steady_part_of_the_shot():
    q = made_up(12, shaky=[(0, 4.2), (8.1, 12)])
    best = quality.best_window(q, 0, 12, longest=3.5)
    assert 4.1 <= best.start and best.end <= 8.2 and best.end - best.start == pytest.approx(3.5)
    assert best.steady >= 90 and quality.score(q, 0, 3.5).steady <= 30


def test_the_best_window_avoids_the_soft_part():
    q = made_up(10, soft=[(0, 5.5)])
    best = quality.best_window(q, 0, 10, longest=3.5)
    assert best.start >= 5.4 and best.sharp >= 90


def test_a_shorter_window_is_taken_when_only_a_short_stretch_is_good():
    q = made_up(12, shaky=[(0, 5.0), (6.9, 12)])
    best = quality.best_window(q, 0, 12, longest=3.5, shortest=1.0)
    assert best.end - best.start == pytest.approx(1.75)  # the longest that fits in the 1.9 good seconds
    assert 4.9 <= best.start and best.end <= 7.0
    # ... but length wins when it costs nothing.
    assert quality.best_window(made_up(12), 0, 12, longest=3.5).end - quality.best_window(
        made_up(12), 0, 12, longest=3.5
    ).start == pytest.approx(3.5)


def test_with_nothing_to_choose_between_the_window_sits_past_the_start_of_the_shot():
    best = quality.best_window(made_up(20), 2.0, 12.0, longest=3.5)
    assert best.start == pytest.approx(2.0 + 0.35 * (10.0 - 3.5), abs=0.11)


def test_window_edges_and_short_spans():
    q = made_up(6)
    assert quality.best_window(q, 1.0, 2.2, longest=3.5).end == pytest.approx(2.2)  # the whole short span
    assert quality.best_window(q, 3.0, 3.0, longest=3.5) is None
    assert quality.score(q, 1.0, 1.1) is None  # under three samples
    assert quality.best_window(quality.empty(), 0, 5, longest=3.5) is None
    assert quality.score(q, 4.0, 99.0).end == 99.0  # clamps to what was measured


def test_motion_from_before_the_window_is_not_counted():
    """The first sample's motion is the jump from the previous frame, which may be another shot."""
    q = made_up(6)
    q.dx[30] = 900.0  # a camera cut lands on sample 30 (t = 2.0 s)
    assert quality.score(q, 2.0, 5.0).steady >= 95
    assert quality.score(q, 1.0, 5.0).steady < 50


def test_measurements_survive_the_cache_and_bad_files_are_ignored(tmp_path):
    q = made_up(3, shaky=[(1, 2)])
    quality.save(q, tmp_path / "quality.npz")
    back = quality.load(tmp_path / "quality.npz")
    assert back.n == q.n and np.allclose(back.dx, q.dx) and back.fps == q.fps
    (tmp_path / "junk.npz").write_bytes(b"not an archive")
    assert quality.load(tmp_path / "junk.npz") is None and quality.load(tmp_path / "missing.npz") is None
    np.savez(tmp_path / "old.npz", version=0, fps=15.0, sharp=q.sharp, bad=q.bad, dx=q.dx, dy=q.dy, sure=q.sure)
    assert quality.load(tmp_path / "old.npz") is None


# ------------------------------------------------------------------------------ through the pipeline


def rc(ws: Path, *args) -> str:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, [str(a) for a in args], catch_exceptions=False)
    finally:
        os.chdir(cwd)
    assert res.exit_code == 0, res.output
    return res.output


@needs_ffmpeg
def test_draft_footage_md_and_the_picks_sheet_use_the_best_window(texture, tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    steady_middle = f"if(between(t,4.5,8.5),480,{SHAKE_X})"
    shoot(texture, footage / "a_mixed.mp4", 13, x=steady_middle, y=f"if(between(t,4.5,8.5),270,{SHAKE_Y})")
    shoot(texture, footage / "b_shaky.mp4", 6, x=SHAKE_X, y=SHAKE_Y)
    shoot(texture, footage / "c_soft.mp4", 6, then="gblur=sigma=6")
    ws = tmp_path / "ws"
    ws.mkdir()
    rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "none"'))
    rc(ws, "new", "p", footage, "--order", "name")
    rc(ws, "ingest", "p")
    proj = ws / "projects" / "p"
    caches = [p for p in (ws / ".cache").iterdir() if (p / "quality.npz").is_file()]
    assert len(caches) == 3  # measured at ingest

    rc(ws, "pack", "p", "--no-sheets")
    md = (proj / "analysis" / "footage.md").read_text()
    line = next(ln for ln in md.splitlines() if ln.startswith("b-roll 0.0–13.0: best "))
    a, b = (float(v) for v in line.split("best ")[1].split(" ·")[0].split("–"))
    assert 4.3 <= a and b <= 8.7 and b - a == pytest.approx(3.5, abs=0.05)
    assert "sharp " in line and "steady " in line and "score " in line
    assert "`b-roll a–b: best c–d`" in md

    rc(ws, "draft", "p")
    items = json.loads((proj / "plan.json").read_text())["items"]
    mixed = next(it for it in items if it["clip"] == "C001")
    assert 4.3 <= mixed["in"] and mixed["out"] <= 8.7  # not the shaky first seconds
    assert "steady" in mixed["why"] and "score" in mixed["why"]

    out = rc(ws, "broll", "p", "--count", "1")
    assert "best:\n  C001" in out and "worst:\n  C00" in out and "wrote projects/p/analysis/broll_picks.jpg" in out
    with Image.open(proj / "analysis" / "broll_picks.jpg") as sheet:
        assert sheet.width > 900 and sheet.height > 300
    assert rc(ws, "build", "p", "--no-preview", "--no-reel")


def test_without_measurements_the_draft_picks_as_it_did_before(fake, monkeypatch):
    from roughcut import broll

    monkeypatch.setattr(broll, "load_quality", lambda project, src: quality.empty())
    src = fake.add("C001", 12.0, [])
    cands = broll.candidates(fake.project, src, fake.analyses["C001"])
    assert len(cands) == 1 and cands[0].best is None and cands[0].line() == "b-roll 0.0–12.0: not scored"
