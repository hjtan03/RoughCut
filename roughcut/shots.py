"""Camera-cut (shot boundary) detection and per-frame picture stats.

Travel footage is often pre-assembled (a phone "day" file, a GoPro chapter
joined with others), so one file can hold many shots. A rough-cut range must
never cross one of these cuts, or the viewer sees a flash of the wrong shot.

Method: decode tiny 64x36 frames, then per frame compute
- a colour-histogram distance to the previous frame (0..1),
- the mean absolute grey difference (0..255).
A cut is a spike well above the local level in either signal. A spike that
returns to the previous picture within 3 frames is a camera flash, not a cut.
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

from .media import hw_decode

W, H = 64, 36
_BINS = 8  # per channel -> 512-bin histogram


@dataclass
class Shot:
    start: float
    end: float
    luma: float  # mean brightness 0..255
    motion: float  # mean grey diff per frame (camera/subject movement)

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_list(self) -> list:
        return [round(self.start, 3), round(self.end, 3), round(self.luma, 1), round(self.motion, 2)]

    @classmethod
    def from_list(cls, v: list) -> Shot:
        return cls(float(v[0]), float(v[1]), float(v[2]), float(v[3]))


@dataclass
class PictureStats:
    fps: float
    luma: np.ndarray  # per frame
    diff: np.ndarray  # grey diff to previous frame
    hist: np.ndarray  # histogram distance to previous frame
    skip: np.ndarray | None = None  # (n, 3): histogram distance to frames i-2, i-3, i-4
    gskip: np.ndarray | None = None  # (n, 3): mean grey difference to frames i-2, i-3, i-4


def decode_stats(path: Path, rate: Fraction, max_fps: float = 60.0) -> PictureStats:
    """Stream tiny frames through ffmpeg; never holds the whole video in memory."""
    # Always resample onto the grid we are about to count in. Without the fps filter ffmpeg writes
    # raw frames on the stream's own grid (r_frame_rate, with frames repeated or dropped for
    # variable-rate files); if that is not exactly `rate`, frame number / rate drifts away from
    # the real time of the frame and every detected cut lands late or early.
    if float(rate) > max_fps:  # high-frame-rate footage: sample down, cuts are still found to 1/60 s
        rate = Fraction(max_fps).limit_denominator(1001)
    fps = float(rate)
    vf = f"fps={rate.numerator}/{rate.denominator},scale={W}:{H}:flags=area,format=rgb24"
    # A file, not a pipe: a damaged clip can produce more messages than a pipe holds, and ffmpeg then
    # waits forever for somebody to read them.
    errors = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", *hw_decode(), "-i", str(path), "-map", "0:v:0", "-vf", vf, "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE,
        stderr=errors,
        stdin=subprocess.DEVNULL,
    )
    frame_bytes = W * H * 3
    chunk = 2048
    luma, diff, hist, skip, gskip = [], [], [], [], []
    tail = np.zeros((0, _BINS**3), np.float32)  # last 4 histograms of the previous chunk
    gtail = np.zeros((0, H, W), np.float32)  # last 4 grey frames of the previous chunk
    assert proc.stdout is not None
    while True:
        buf = proc.stdout.read(frame_bytes * chunk)
        if not buf:
            break
        n = len(buf) // frame_bytes
        if n == 0:
            break
        f = np.frombuffer(buf[: n * frame_bytes], np.uint8).reshape(n, H, W, 3)
        grey = f.astype(np.float32).mean(axis=3)
        q = (f // (256 // _BINS)).astype(np.int32)
        codes = (q[..., 0] * _BINS + q[..., 1]) * _BINS + q[..., 2]
        h = np.stack([np.bincount(c.ravel(), minlength=_BINS**3) for c in codes]).astype(np.float32) / (W * H)
        ext = np.concatenate([tail, h])  # histories reach back into the previous chunk
        gext = np.concatenate([gtail, grey])
        off = len(tail)

        def dist(k: int) -> np.ndarray:
            idx = np.arange(n) + off - k
            d = 0.5 * np.abs(h - ext[np.maximum(idx, 0)]).sum(axis=1)
            d[idx < 0] = 0.0
            return d

        def gdist(k: int) -> np.ndarray:
            idx = np.arange(n) + off - k
            d = np.abs(grey - gext[np.maximum(idx, 0)]).mean(axis=(1, 2))
            d[idx < 0] = 0.0
            return d

        luma.append(grey.mean(axis=(1, 2)))
        diff.append(gdist(1))
        hist.append(dist(1))
        skip.append(np.stack([dist(2), dist(3), dist(4)], axis=1))
        gskip.append(np.stack([gdist(2), gdist(3), gdist(4)], axis=1))
        tail = ext[-4:]
        gtail = gext[-4:]
    proc.wait()
    errors.seek(0)
    err = errors.read().decode(errors="replace")
    errors.close()
    if proc.returncode != 0 and not luma:
        raise RuntimeError(f"ffmpeg could not decode {path.name}: {err.strip()[-300:]}")

    def cat(xs: list[np.ndarray]) -> np.ndarray:
        return np.concatenate(xs).astype(np.float32) if xs else np.zeros(0, np.float32)

    sk = np.concatenate(skip).astype(np.float32) if skip else np.zeros((0, 3), np.float32)
    gsk = np.concatenate(gskip).astype(np.float32) if gskip else np.zeros((0, 3), np.float32)
    return PictureStats(fps=fps, luma=cat(luma), diff=cat(diff), hist=cat(hist), skip=sk, gskip=gsk)


def detect_cuts(stats: PictureStats, hist_threshold: float = 0.55, min_gap_s: float = 0.2) -> list[int]:
    """Frame indices where a new shot starts."""
    h, d = stats.hist, stats.diff
    n = len(h)
    if n < 3:
        return []
    win = max(5, int(stats.fps * 0.5))
    cuts: list[int] = []
    for i in range(1, n):
        lo, hi = max(1, i - win), min(n, i + win + 1)
        # Local level, excluding the candidate frame and its neighbours.
        ctx_h = np.concatenate([h[lo : max(lo, i - 1)], h[i + 2 : hi]])
        ctx_d = np.concatenate([d[lo : max(lo, i - 1)], d[i + 2 : hi]])
        local_h = float(np.median(ctx_h)) if len(ctx_h) >= 3 else 0.0
        local_d = float(np.median(ctx_d)) if len(ctx_d) >= 3 else 0.0
        hist_cut = h[i] >= hist_threshold and h[i] > 2.5 * local_h + 0.12
        # Same colours, different picture: a punch-in / jump cut within one scene. The structure changes
        # in a single frame while the frames around it barely move.
        grey_cut = d[i] >= 10 and d[i] > 5.0 * local_d + 6
        if not (hist_cut or grey_cut):
            continue
        # Must be the local maximum (a dissolve or fast pan spreads over frames; a cut is a single spike).
        if h[i] < h[max(1, i - 2) : min(n, i + 3)].max() and d[i] < d[max(1, i - 2) : min(n, i + 3)].max():
            continue
        if _is_flash(stats, i):
            continue
        if cuts and (i - cuts[-1]) / stats.fps < min_gap_s:
            continue
        cuts.append(i)
    return cuts


def _is_flash(stats: PictureStats, i: int) -> bool:
    """A flash (or a 1-3 frame glitch): the picture changes and comes back to what it was.

    Rise at i: frame i+k (k=1..3) looks like frame i-1 again.
    Fall at i: frame i looks like a frame from just before the glitch (i-2..i-4).
    """
    sk, gs = stats.skip, stats.gskip
    if sk is None or gs is None or not len(sk):
        return False
    n = len(stats.hist)
    jump = max(float(stats.diff[i]), 1.0)

    def same(j: int, k: int) -> bool:
        """Frame j looks like frame j-k: same colours AND same structure (a punch-in changes structure)."""
        return sk[j, k - 2] < 0.15 and gs[j, k - 2] < max(3.0, 0.25 * jump)

    for k in range(1, 4):  # rise at i: frame i+k is the picture from before the glitch (frame i-1)
        j = i + k
        if j < n and same(j, k + 1):
            return True
    for k in range(2, 5):  # fall at i: frame i is the picture from just before the glitch (i-k)
        if i - k >= 0 and same(i, k) and stats.diff[i - k + 1] > 0.5 * jump:
            return True
    return False


def shots_from(stats: PictureStats, cut_frames: list[int], duration: float) -> list[Shot]:
    bounds = [0, *cut_frames, len(stats.luma)]
    shots = []
    for a, b in zip(bounds, bounds[1:]):
        if b <= a:
            continue
        start = a / stats.fps
        end = min(duration, b / stats.fps) if b == len(stats.luma) else b / stats.fps
        inner = stats.diff[a + 1 : b] if b - a > 1 else stats.diff[a:b]
        shots.append(
            Shot(
                start=start,
                end=max(end, start),
                luma=float(stats.luma[a:b].mean()),
                motion=float(inner.mean()) if len(inner) else 0.0,
            )
        )
    if shots:
        shots[-1].end = duration
    return shots


def analyze_picture(
    path: Path, rate: Fraction, duration: float, hist_threshold: float
) -> tuple[list[Shot], PictureStats]:
    stats = decode_stats(path, rate)
    cuts = detect_cuts(stats, hist_threshold=hist_threshold)
    return shots_from(stats, cuts, duration), stats


def save_stats(stats: PictureStats, path: Path) -> None:
    from .cachefile import write_npz

    write_npz(
        path,
        fps=np.array([stats.fps]),
        luma=stats.luma.astype(np.float16),
        diff=stats.diff.astype(np.float16),
        hist=stats.hist.astype(np.float16),
        skip=(stats.skip if stats.skip is not None else np.zeros((0, 3))).astype(np.float16),
        gskip=(stats.gskip if stats.gskip is not None else np.zeros((0, 3))).astype(np.float16),
    )


def load_stats(path: Path) -> PictureStats:
    d = np.load(path)
    return PictureStats(
        fps=float(d["fps"][0]),
        luma=d["luma"].astype(np.float32),
        diff=d["diff"].astype(np.float32),
        hist=d["hist"].astype(np.float32),
        skip=d["skip"].astype(np.float32) if "skip" in d else None,
        gskip=d["gskip"].astype(np.float32) if "gskip" in d else None,
    )
