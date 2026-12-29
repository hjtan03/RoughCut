"""How usable a stretch of picture is as b-roll: sharpness, shake, exposure, smoothness of motion.

One pass over each file (its proxy when there is one) at 15 frames a second gives four numbers per
frame, cached as `quality.npz`. Any window of the file can then be scored without decoding again,
which is what lets the draft pick the best 1–3.5 s of a shot instead of its start.

The four measurements:

- sharpness: variance of the Laplacian at 540p. Out-of-focus and motion-blurred frames score low.
- shake: how much the frame-to-frame global motion (phase correlation) departs from its own
  half-second average. A gimbal pan moves a lot but evenly, so it scores steady; handheld jitters.
- exposure: the share of the frame that is clipped white or crushed black.
- smoothness: how much the half-second-averaged motion itself speeds up, slows down or reverses.
  A pan that starts, stops or hunts scores low; a constant move or a locked-off shot scores high.

Scores are 0–100, higher is better. Within one shot they are directly comparable (same subject), so
picking the best window is sound. Between shots, sharpness depends on the subject (foliage has
more edges than sky), so treat cross-shot ranking as a guide, not a verdict.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .media import decode_args

VERSION = 1
FPS = 15.0
W, H = 960, 540  # sharpness is measured here
MW, MH = 320, 180  # motion is measured here
CLIPPED, CRUSHED = 233, 18  # video-range luma: at or past these there is no detail left

# What maps a measurement onto 0–100.
SHARP_LOW, SHARP_HIGH = 3.0, 300.0  # Laplacian variance: mush .. crisp (log scale between)
JITTER_HALF = 4.0  # % of frame width per second of jitter that halves the steady score
ACCEL_HALF = 25.0  # % of width per second^2 of speed change that halves smoothness
BAD_EXPOSURE_FULL = 0.50  # this share of the frame without detail scores 0
WEIGHTS = {"sharp": 0.35, "steady": 0.30, "exposure": 0.15, "smooth": 0.20}


@dataclass
class Quality:
    """Per-sample measurements at `fps`. Motion row i is the move from sample i-1 to i."""

    fps: float
    sharp: np.ndarray  # Laplacian variance
    bad: np.ndarray  # share of pixels clipped or crushed, 0..1
    dx: np.ndarray  # global motion, % of frame width per second
    dy: np.ndarray
    sure: np.ndarray  # phase-correlation response 0..1 (low = no texture to track)
    basis: str = ""  # the picture it was measured from ("proxy 540", "original"); "" = not recorded

    @property
    def n(self) -> int:
        return len(self.sharp)


@dataclass
class Score:
    start: float
    end: float
    sharp: int
    steady: int
    exposure: int
    smooth: int
    total: int
    moving: bool = False

    def text(self) -> str:
        return (
            f"sharp {self.sharp} · steady {self.steady} · exposure {self.exposure} · smooth {self.smooth}"
            f" · score {self.total}"
        )


def empty() -> Quality:
    z = np.zeros(0, np.float32)
    return Quality(FPS, z, z, z, z, z)


def measure(path: Path) -> Quality:
    """Decode once at 15 fps and measure every sample. Streams; never holds the video in memory."""
    vf = f"fps={FPS},scale={W}:{H}:flags=bilinear,format=gray"
    # A file, not a pipe: a damaged clip can produce more messages than a pipe holds, and ffmpeg then
    # waits forever for somebody to read them.
    errors = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            *decode_args(path),
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-vf",
            vf,
            "-f",
            "rawvideo",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=errors,
        stdin=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    size = W * H
    window = cv2.createHanningWindow((MW, MH), cv2.CV_32F)
    sharp, bad, dx, dy, sure = [], [], [], [], []
    prev = None
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(H, W)
        sharp.append(float(cv2.Laplacian(frame, cv2.CV_32F).var()))
        bad.append(float(np.count_nonzero((frame >= CLIPPED) | (frame <= CRUSHED))) / size)
        small = cv2.resize(frame, (MW, MH), interpolation=cv2.INTER_AREA).astype(np.float32)
        if prev is None:
            move: Sequence[float] = (0.0, 0.0)
            resp = 0.0
        else:
            move, resp = cv2.phaseCorrelate(prev, small, window)
        prev = small
        dx.append(move[0] / MW * 100.0 * FPS)
        dy.append(move[1] / MW * 100.0 * FPS)
        sure.append(resp)
    proc.wait()
    errors.seek(0)
    err = errors.read().decode(errors="replace")
    errors.close()
    if proc.returncode != 0 and not sharp:
        raise RuntimeError(f"ffmpeg could not decode {path.name}: {err.strip()[-300:]}")

    def arr(v: list[float]) -> np.ndarray:
        return np.asarray(v, np.float32)

    return Quality(FPS, arr(sharp), arr(bad), arr(dx), arr(dy), arr(sure))


def save(q: Quality, path: Path) -> None:
    tmp = path.with_name(path.name + ".tmp.npz")
    np.savez_compressed(
        tmp, version=VERSION, fps=q.fps, sharp=q.sharp, bad=q.bad, dx=q.dx, dy=q.dy, sure=q.sure, basis=q.basis
    )
    tmp.replace(path)


def load(path: Path) -> Quality | None:
    """The cached measurements, or None when there are none this version can use."""
    try:
        with np.load(path) as d:
            if int(d["version"]) != VERSION:
                return None
            return Quality(
                float(d["fps"]),
                d["sharp"],
                d["bad"],
                d["dx"],
                d["dy"],
                d["sure"],
                str(d["basis"]) if "basis" in d else "",
            )
    except (OSError, ValueError, KeyError, EOFError):
        return None


def _smooth(v: np.ndarray, fps: float, seconds: float = 0.5) -> np.ndarray:
    k = max(3, int(round(seconds * fps)) | 1)
    if len(v) < k:
        return np.full_like(v, v.mean() if len(v) else 0.0)
    pad = k // 2
    padded = np.pad(v, pad, mode="edge")
    return np.convolve(padded, np.ones(k, np.float32) / k, mode="valid")


def score(q: Quality, t0: float, t1: float) -> Score | None:
    """Score the window [t0, t1). None when it holds fewer than three samples."""
    a, b = int(np.ceil(t0 * q.fps - 1e-6)), int(np.floor(t1 * q.fps + 1e-6))
    a, b = max(0, a), min(q.n, b)
    if b - a < 3:
        return None
    # Scored per frame, then averaged: a window that is soft for half its length is half as good.
    per_frame = np.log(np.maximum(q.sharp[a:b], 1e-3) / SHARP_LOW) / np.log(SHARP_HIGH / SHARP_LOW)
    s_sharp = 100.0 * float(np.clip(per_frame, 0.0, 1.0).mean())
    s_exp = 100.0 * (1.0 - min(1.0, float(q.bad[a:b].mean()) / BAD_EXPOSURE_FULL))
    # Motion into sample a comes from the frame before the window (maybe another shot): leave it out.
    dx, dy = q.dx[a + 1 : b].astype(np.float64), q.dy[a + 1 : b].astype(np.float64)
    # Shake is what is left after a 0.2 s average (several wobbles a second); a slow, deliberate
    # change of speed survives that average and is judged as smoothness instead.
    jx, jy = _smooth(dx, q.fps, 0.2), _smooth(dy, q.fps, 0.2)
    jitter = float(np.sqrt(np.mean((dx - jx) ** 2 + (dy - jy) ** 2))) if len(dx) else 0.0
    sx, sy = _smooth(dx, q.fps), _smooth(dy, q.fps)
    if len(sx) > 1:
        accel = float(np.sqrt(np.mean(np.diff(sx) ** 2 + np.diff(sy) ** 2))) * q.fps
    else:
        accel = 0.0
    speed = float(np.mean(np.hypot(sx, sy))) if len(sx) else 0.0
    s_steady = 100.0 * 0.5 ** (jitter / JITTER_HALF)
    s_smooth = 100.0 * 0.5 ** (accel / ACCEL_HALF)
    parts = {"sharp": s_sharp, "steady": s_steady, "exposure": s_exp, "smooth": s_smooth}
    total = float(np.exp(sum(w * np.log(parts[k] + 1.0) for k, w in WEIGHTS.items()))) - 1.0
    return Score(
        round(t0, 2),
        round(t1, 2),
        round(s_sharp),
        round(s_steady),
        round(s_exp),
        round(s_smooth),
        round(total),
        moving=speed >= 2.0,
    )


def best_window(
    q: Quality,
    t0: float,
    t1: float,
    longest: float,
    shortest: float = 1.0,
    step: float = 0.2,
    prefer: float | None = None,
) -> Score | None:
    """The best-scoring window inside [t0, t1]: as long as `longest` if that costs nothing, shorter
    (down to `shortest`) when a shorter stretch is clearly better. Ties go to the window whose start
    is nearest `prefer` (default: 35% of the way in, past the settle at the start of a shot)."""
    span = t1 - t0
    if span <= 0:
        return None
    longest = min(longest, span)
    shortest = min(shortest, longest)
    lengths = sorted(
        {round(x, 2) for x in (longest, 2.5, 1.75, shortest) if shortest - 1e-9 <= x <= longest + 1e-9}, reverse=True
    )
    found: list[Score] = []
    for length in lengths:
        want = t0 + 0.35 * (span - length) if prefer is None else prefer
        starts = np.arange(t0, t1 - length + 1e-6, step) if span - length > step else np.array([t0])
        best = None
        for s0 in starts:
            sc = score(q, float(s0), float(s0) + length)
            if sc is None:
                continue
            key = (sc.total, -abs(float(s0) - want))
            if best is None or key > best[0]:
                best = (key, sc)
        if best:
            found.append(best[1])
    if not found:
        return None
    top = max(sc.total for sc in found)
    # The longest window within 5 points of the best: length is worth having.
    return next(sc for sc in found if sc.total >= top - 5)
