"""Filler words ("um", "uh") in talking: which ones the build cuts, and how it reports them.
Audio is synthetic (tests/synth.py) and goes through the real analysis."""
from __future__ import annotations

import pytest

from roughcut.report import cut_frames, filler_lines
from roughcut.transcribe import Word

from . import synth

#           start, end, text, confidence
BEFORE = [(1.00, 1.45, "so", 0.95), (1.50, 2.00, "today", 0.95)]
AFTER = [(3.60, 4.05, "the", 0.95), (4.10, 4.60, "market", 0.95), (4.65, 5.10, "is", 0.95), (5.15, 5.70, "huge", 0.95)]
UM = (2.55, 3.05)     # where the filler is (or where the recogniser says one is)


def _words(spec):
    return [Word(text=t, start=s, end=e, prob=p) for s, e, t, p in spec]


def _sound(spec, um=None, extra=()):
    parts = [(s, synth.voice(e - s, seed=i)) for i, (s, e, _t, _p) in enumerate(spec)]
    if um is not None:
        parts.append((UM[0], um))
    return synth.mix(8.0, parts + list(extra))


def _build(fake, tmp_path, spec, samples, **item):
    fake.add("C001", 8.0, _words(spec))
    feat = synth.features(tmp_path, samples)
    fake.audio["C001"] = feat
    fake.analyses["C001"].speech_level = round(feat.speech_level(), 1)
    plan = {"schema": "roughcut.plan/1", "title": "t", "captions": "spoken",
            "items": [{"clip": "C001", "in": 0.5, "out": 6.5, "why": "x", **item}]}
    return fake.builder(plan).build()


def _kept_words(tl):
    return [w.text for p in tl.pieces for w in p.words]


def _filler_removals(tl):
    return [r for r in tl.removed if r.reason.startswith("filler")]


def test_low_confidence_um_over_a_real_hum_is_cut(fake, tmp_path):
    """The real case: an audible "um" the recogniser gave 0.2. It used to stay in as its own shot."""
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    assert "Um," not in _kept_words(tl)
    assert len(tl.pieces) == 2
    gone = _filler_removals(tl)
    assert len(gone) == 1 and gone[0].start < UM[0] and gone[0].end > UM[1]     # the whole um is inside the cut
    assert all("um" not in c.text.lower() for c in tl.captions)


def test_low_confidence_um_over_silence_is_not_a_reason_to_cut(fake, tmp_path):
    """Made up by the recogniser: nothing was said there. It must not force a cut the pause
    rules would not make, and it must not be reported as a removed filler."""
    close = [(s - 1.3, e - 1.3, t, p) for s, e, t, p in AFTER]        # next word 0.3 s after "today": no real pause
    spec = BEFORE + [(2.05, 2.25, "um", 0.21)] + close
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + close))
    assert len(tl.pieces) == 1
    assert _filler_removals(tl) == []


def test_confident_um_is_cut_as_before(fake, tmp_path):
    spec = BEFORE + [(*UM, "um", 0.93)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    assert "um" not in _kept_words(tl) and len(_filler_removals(tl)) == 1


def test_a_voiced_blip_shorter_than_any_um_does_not_count(fake, tmp_path):
    close = [(s - 1.3, e - 1.3, t, p) for s, e, t, p in AFTER]
    spec = BEFORE + [(2.05, 2.25, "uh", 0.2)] + close
    samples = _sound(BEFORE + close, extra=[(2.12, synth.hum(0.06))])   # 60 ms: a click, not an "uh"
    tl = _build(fake, tmp_path, spec, samples)
    assert len(tl.pieces) == 1 and _filler_removals(tl) == []


def test_low_confidence_real_words_are_never_fillers(fake, tmp_path):
    spec = BEFORE + [(*UM, "yeah", 0.2)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.voice(UM[1] - UM[0], seed=7)))
    assert "yeah" in _kept_words(tl) and _filler_removals(tl) == []


def test_untightened_item_keeps_the_um_but_captions_skip_it(fake, tmp_path):
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])), tighten=False)
    assert "Um," in _kept_words(tl)
    assert all("um" not in c.text.lower() for c in tl.captions)


def test_report_lists_each_removed_filler_with_source_and_timeline_time(fake, tmp_path):
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    r = _filler_removals(tl)[0]
    second = tl.pieces[1]
    assert cut_frames(tl, "C001", r.start, r.end) == [second.tl_start]
    lines = filler_lines(tl)
    assert lines[0] == "### Fillers removed"
    row = next(line for line in lines if line.startswith("| C001"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1] == f"{r.start:.2f}–{r.end:.2f}s" and cells[3] == "Um,"
    from roughcut.timebase import frames_to_timecode
    assert cells[4] == frames_to_timecode(second.tl_start, tl.rate)


def test_no_fillers_no_section(fake, tmp_path):
    tl = _build(fake, tmp_path, BEFORE + AFTER, _sound(BEFORE + AFTER))
    assert filler_lines(tl) == []
    assert any("pause" in r.reason for r in tl.removed)       # the 1.6 s gap is still cut, as a pause
