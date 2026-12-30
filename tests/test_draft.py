import pytest

from roughcut.config import Settings
from roughcut.draft import Take, find_retakes, retake_score
from roughcut.transcribe import Word, normalize


def join(parts) -> str:
    return " ".join(parts)


def n(text: str) -> list[str]:
    return normalize(text).split()


@pytest.mark.parametrize(
    "early,late,is_retake",
    [
        ("so today we're going to", "so today we're going to try the stinky tofu", True),  # false start
        ("so today we're gonna", "so today we're going to try", True),  # gonna = going to
        ("we went to the beach", "we went to the museum after lunch", False),  # shares a head only
        ("the most important thing is safety first", "the most important thing is safety first always", True),
        ("this is the best tofu ever", "this is the best tofu i've ever had", True),  # near-identical line
        ("let's go", "let's go", False),  # short exclamation twice
        ("let's go", "let's go to the night market right now", True),  # 2-word false start, long retake
        ("okay we just landed", "the market is huge", False),
        ("wait wait", "wait what is that", False),
        ("i love this place so much", "honestly the food here is incredible", False),
        ("we are going to try", "we are going to", False),  # later one is shorter: not a retake
        # Broken off and started again another way: same opening, and the first try stops mid-thought.
        ("so the first thing we are going to", "so the first thing i learned is that standing is fast", True),
        ("i think this is the", "i think this is probably my favourite one", True),
        ("we went to the market", "we went to the temple after that", False),  # two finished sentences
        ("so the plan is simple", "so the plan is to walk all day", False),  # finished: both stay
        ("and then we", "and then we got lost", True),  # (already a retake: an exact head)
    ],
)
def test_retake_score(early, late, is_retake):
    assert (retake_score(n(early), n(late)) >= 0.82) == is_retake


def test_a_false_start_with_no_pause_is_split_off_and_dropped(fake, monkeypatch):
    """One clip, one breath: "So the first thing we are going to. So the first thing I learned is…".
    The draft kept both, because a take was whatever came between two pauses."""
    from roughcut import draft as draft_mod

    said = "So the first thing we are going to. So the first thing I learned is that standing makes you eat fast."
    words = [Word(t, 0.4 + i * 0.3, 0.4 + i * 0.3 + 0.25, 0.95) for i, t in enumerate(said.split())]
    fake.add("C001", 12.0, words)
    takes = draft_mod._takes(fake.analyses["C001"], set())
    assert [t.text for t in takes] == [
        "So the first thing we are going to.",
        "So the first thing I learned is that standing makes you eat fast.",
    ]
    assert find_retakes(takes, Settings()) == {0: (1, 1.0)}


def test_sentences_that_only_share_an_opening_stay_one_take(fake):
    from roughcut import draft as draft_mod

    said = "We went to the market. We went to the temple. Then we slept."
    words = [Word(t, 0.4 + i * 0.3, 0.4 + i * 0.3 + 0.25, 0.95) for i, t in enumerate(said.split())]
    fake.add("C001", 12.0, words)
    takes = draft_mod._takes(fake.analyses["C001"], set())
    assert find_retakes(takes, Settings()) == {}
    assert join(t.text for t in takes) == said


def _take(text, start):
    words = [Word(t, start + i * 0.3, start + i * 0.3 + 0.25) for i, t in enumerate(text.split())]
    return Take(words, n(text))


def test_find_retakes_respects_window_and_keeps_last():
    s = Settings()
    takes = [
        _take("so the first thing we are going to", 0),
        _take("so the first thing we are going to", 5),
        _take("so the first thing we are going to try is this", 9),
    ]
    rejected = find_retakes(takes, s)
    assert set(rejected) == {0, 1}
    far = [_take("let me know what you think below", 0), _take("let me know what you think below", 500)]
    assert find_retakes(far, s) == {}
