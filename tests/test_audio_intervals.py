"""audio.intervals: a run of exactly the minimum length counts wherever it starts."""

from __future__ import annotations

import numpy as np

from roughcut import audio


def test_a_run_exactly_the_minimum_length_is_kept_wherever_it_starts():
    """`e - s >= min_len_s` on float products of 0.01: a 0.15 s run (the shortest "uh") was kept at
    some start positions and dropped at others."""
    for length, min_len in ((15, 0.15), (20, 0.2), (35, 0.35)):
        kept = []
        for start in range(0, 200):
            mask = np.zeros(400, bool)
            mask[start : start + length] = True
            kept.append(len(audio.intervals(mask, min_len_s=min_len)) == 1)
        assert all(kept), f"{min_len}: dropped at {kept.count(False)} of {len(kept)} start positions"


def test_a_run_one_step_short_of_the_minimum_is_still_dropped():
    for start in range(0, 200):
        mask = np.zeros(400, bool)
        mask[start : start + 14] = True
        assert audio.intervals(mask, min_len_s=0.15) == []
