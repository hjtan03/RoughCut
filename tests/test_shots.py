import numpy as np

from roughcut.shots import PictureStats, detect_cuts


def stats_from(frames_hist: list[int], luma: list[float], diff: list[float] | None = None, fps=30.0):
    """Build PictureStats from a 'scene id' per frame: equal ids = same picture."""
    n = len(frames_hist)
    ids = np.array(frames_hist)
    hist = np.zeros(n, np.float32)
    skip = np.zeros((n, 3), np.float32)
    for i in range(1, n):
        hist[i] = 0.9 if ids[i] != ids[i - 1] else 0.01
        for k in (2, 3, 4):
            skip[i, k - 2] = 0.9 if i - k >= 0 and ids[i] != ids[i - k] else (0.01 if i - k >= 0 else 0.0)
    d = np.array(diff if diff is not None else [40.0 if i and ids[i] != ids[i - 1] else 1.0 for i in range(n)],
                 np.float32)
    gskip = np.where(skip > 0.5, 40.0, 1.0).astype(np.float32)
    return PictureStats(fps=fps, luma=np.array(luma, np.float32), diff=d, hist=hist, skip=skip, gskip=gskip)


def test_plain_cut_found():
    ids = [0] * 60 + [1] * 60
    assert detect_cuts(stats_from(ids, [100] * 120)) == [60]


def test_two_frame_flash_is_not_a_cut():
    ids = [0] * 60 + [9, 9] + [0] * 60
    luma = [100] * 60 + [250, 250] + [100] * 60
    assert detect_cuts(stats_from(ids, luma)) == []


def test_punch_in_same_colours_is_a_cut():
    n = 120
    ids = [0] * n
    hist_like = stats_from(ids, [100] * n)
    hist_like.diff[60] = 23.0  # structure jumps, colours don't
    hist_like.hist[60] = 0.19
    hist_like.gskip[60:64, :] = 23.0  # every later frame differs structurally from the frames before the cut
    assert detect_cuts(hist_like) == [60]


def test_handheld_motion_is_not_a_cut():
    rng = np.random.default_rng(1)
    n = 300
    s = stats_from([0] * n, [100] * n, diff=list(6 + 3 * rng.random(n)))
    s.hist[:] = 0.05 + 0.05 * rng.random(n)
    assert detect_cuts(s) == []


def test_cuts_closer_than_min_gap_collapse():
    ids = [0] * 30 + [1] * 3 + [2] * 60
    cuts = detect_cuts(stats_from(ids, [100] * 93))
    assert cuts == [30]
