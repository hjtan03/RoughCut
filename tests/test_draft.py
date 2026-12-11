import pytest

from roughcut.config import Settings
from roughcut.draft import Take, find_retakes, retake_score
from roughcut.transcribe import Word, normalize


def n(text: str) -> list[str]:
    return normalize(text).split()


@pytest.mark.parametrize("early,late,is_retake", [
    ("so today we're going to", "so today we're going to try the stinky tofu", True),      # false start
    ("so today we're gonna", "so today we're going to try", True),                           # gonna = going to
    ("we went to the beach", "we went to the museum after lunch", False),                    # shares a head only
    ("the most important thing is safety first", "the most important thing is safety first always", True),
    ("this is the best tofu ever", "this is the best tofu i've ever had", True),            # near-identical line
    ("let's go", "let's go", False),                                                          # short exclamation twice
    ("let's go", "let's go to the night market right now", True),                            # 2-word false start, long retake
    ("okay we just landed", "the market is huge", False),
    ("wait wait", "wait what is that", False),
    ("i love this place so much", "honestly the food here is incredible", False),
    ("we are going to try", "we are going to", False),                                       # later one is shorter: not a retake
])
def test_retake_score(early, late, is_retake):
    assert (retake_score(n(early), n(late)) >= 0.82) == is_retake


def _take(text, start):
    words = [Word(t, start + i * 0.3, start + i * 0.3 + 0.25) for i, t in enumerate(text.split())]
    return Take(words, n(text))


def test_find_retakes_respects_window_and_keeps_last():
    s = Settings()
    takes = [_take("so the first thing we are going to", 0), _take("so the first thing we are going to", 5),
             _take("so the first thing we are going to try is this", 9)]
    rejected = find_retakes(takes, s)
    assert set(rejected) == {0, 1}
    far = [_take("let me know what you think below", 0), _take("let me know what you think below", 500)]
    assert find_retakes(far, s) == {}
