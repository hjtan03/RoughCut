"""Anchors never resolve to a frame before the timeline, and a music file that cannot be read is a
plan error with its number, not a bare ffprobe failure."""

from __future__ import annotations

import pytest

from roughcut.build import BuildError

from .conftest import words_from


def _plan(**extra):
    return {
        "schema": "roughcut.plan/1",
        "title": "t",
        "items": [
            {"clip": "C001", "in": 1.0, "out": 4.0, "why": "a", "tighten": False, "snap": False},
            {"clip": "C001", "in": 6.0, "out": 9.0, "why": "b", "tighten": False, "snap": False},
        ],
        **extra,
    }


@pytest.fixture
def one(fake):
    fake.add("C001", 20.0, words_from([(1.2, 1.6, "hello"), (6.2, 6.6, "again")]))
    return fake


@pytest.mark.parametrize("at", [{"item": 1, "offset": -2.0}, {"clip": "C001", "t": 1.5, "offset": -3.0}])
@pytest.mark.parametrize("kind", ["labels", "markers", "music"])
def test_offset_reaching_before_the_start_is_an_error(one, at, kind):
    extra = {
        "labels": [{"text": "Tokyo", "at": at}],
        "markers": [{"at": at, "note": "n"}],
        "music": [{"file": "song.wav", "from": at}],
    }[kind]
    if kind == "music":
        (one.project.workspace.root / "song.wav").parent.mkdir(parents=True, exist_ok=True)
        _wav(one.project.workspace.root / "song.wav")
    with pytest.raises(BuildError) as e:
        one.builder(_plan(**{kind: extra})).build()
    assert len(e.value.errors) == 1
    assert f"{kind}[1]" in e.value.errors[0] and "before the start of the timeline" in e.value.errors[0]


def test_negative_offset_that_stays_inside_the_timeline_is_fine(one):
    tl = one.builder(
        _plan(
            labels=[{"text": "Tokyo", "at": {"item": 2, "offset": -1.0}}],
            markers=[{"at": {"clip": "C001", "t": 6.5, "offset": -0.5}, "note": "n"}],
        )
    ).build()
    rate = float(tl.rate)
    second = [e for e in tl.elements if e.item == 2][0].tl_start
    assert tl.overlays[0].tl_start == second - round(1.0 * rate)
    assert tl.overlays[0].tl_start >= 0
    assert all(m.tl_frame >= 0 for m in tl.markers)


def test_offset_exactly_to_frame_zero_is_allowed(one):
    tl = one.builder(_plan(markers=[{"at": {"item": 2, "offset": -3.0}, "note": "start"}])).build()
    assert [m.tl_frame for m in tl.markers] == [0]


def _wav(path, seconds=2.0):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))


@pytest.mark.parametrize("content", [b"", b"this is not audio at all " * 50], ids=["empty", "not-audio"])
def test_unreadable_music_file_is_a_numbered_plan_error(one, content):
    import shutil

    if not shutil.which("ffprobe"):
        pytest.skip("needs ffprobe")
    root = one.project.workspace.root
    root.mkdir(parents=True, exist_ok=True)
    _wav(root / "good.wav")
    (root / "bad.mp3").write_bytes(content)
    with pytest.raises(BuildError) as e:
        one.builder(_plan(music=[{"file": "good.wav"}, {"file": "bad.mp3"}])).build()
    assert len(e.value.errors) == 1
    msg = e.value.errors[0]
    assert msg.startswith("music[2]: bad.mp3 cannot be read as audio (") and "\n" not in msg
