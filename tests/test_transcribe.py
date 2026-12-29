"""Backend output parsing, with fake mlx_whisper / faster_whisper modules shaped like the real ones."""

import sys
import types
from pathlib import Path

from roughcut import transcribe as tr
from roughcut.config import Settings


def test_mlx_backend_parses_words_and_drops_silent_hallucinations(monkeypatch):
    calls = {}

    def fake_transcribe(audio, **kw):
        calls.update(kw)
        return {
            "language": "en",
            "segments": [
                {
                    "no_speech_prob": 0.1,
                    "avg_logprob": -0.2,
                    "words": [
                        {"word": " Hey", "start": 0.5, "end": 0.8, "probability": 0.9},
                        {"word": " um,", "start": 0.9, "end": 1.1, "probability": 0.8},
                    ],
                },
                {
                    "no_speech_prob": 0.9,
                    "avg_logprob": -1.5,
                    "words": [{"word": " Thanks for watching!", "start": 5.0, "end": 6.0, "probability": 0.3}],
                },
            ],
        }

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=fake_transcribe))
    t = tr.transcribe(Path("a.wav"), Path("a.mov"), Settings(transcriber="mlx"))
    assert [w.text for w in t.words] == ["Hey", "um,"]
    assert calls["path_or_hf_repo"] == "mlx-community/whisper-large-v3-turbo"
    assert calls["word_timestamps"] is True and "um" in calls["initial_prompt"].lower()


def test_faster_whisper_backend(monkeypatch):
    W = types.SimpleNamespace
    seg = W(
        no_speech_prob=0.05,
        avg_logprob=-0.3,
        words=[W(word=" okay", start=1.0, end=1.3, probability=0.95), W(word=" ", start=1.3, end=1.3, probability=1)],
    )

    class Model:
        def __init__(self, name, device, compute_type):
            self.name = name

        def transcribe(self, path, **kw):
            assert kw["word_timestamps"] and kw["vad_filter"]
            return iter([seg]), W(language="en")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    tr._FW_CACHE.clear()
    t = tr.transcribe(Path("a.wav"), Path("a.mov"), Settings(transcriber="faster-whisper"))
    assert [w.text for w in t.words] == ["okay"] and t.language == "en"


def test_clean_drops_a_confident_line_that_sits_in_silence():
    """In the silent second shot of 105 clips the recogniser wrote "you." (0.02 to 0.6 s long,
    confidence 0.998) with no voice activity anywhere near it. It stayed in the transcript, the
    draft cut a "talking" item from each, and spoken captions would have shown it."""
    words = [
        tr.Word("so", 1.0, 1.3, 0.9),
        tr.Word("today", 1.35, 1.9, 0.9),
        tr.Word("you.", 31.78, 31.80, 0.998),
        tr.Word("Thank", 40.0, 40.3, 0.97),
        tr.Word("you.", 40.3, 40.6, 0.97),
        tr.Word("okay", 50.0, 50.4, 0.6),
        tr.Word("bye", 50.5, 50.8, 0.99),
    ]
    t = tr.Transcript(words=words, segments=[[0, 1], [2], [3, 4], [5, 6]])
    c = tr.clean(t, vad_speech=[(0.9, 2.0), (50.45, 50.9)])
    # Lines 2 and 3 have no voice under any word: gone, however sure the recogniser was. Line 4
    # has voice under one of its words, so it is a real line and its confident words all stay.
    assert [w.text for w in c.words] == ["so", "today", "okay", "bye"]
    assert c.segments == [[0, 1], [2, 3]]
    # A transcript the user supplied is not second-guessed.
    given = tr.Transcript(words=words, segments=[[0, 1], [2], [3, 4], [5, 6]], backend="sidecar")
    assert len(tr.clean(given, vad_speech=[(0.9, 2.0), (50.45, 50.9)]).words) == len(words)


def test_clean_drops_whisper_loops_and_voiceless_low_confidence():
    words = [tr.Word("hello", 0, 0.5, 0.9), tr.Word("ghost", 10, 10.5, 0.2)] + [
        tr.Word("thank you", 20 + k, 20.5 + k, 0.9) for k in range(3)
    ]
    t = tr.Transcript(words=words, segments=[[0], [1], [2], [3], [4]])
    c = tr.clean(t, vad_speech=[(0, 1), (19.5, 23)])
    assert [w.text for w in c.words] == ["hello", "thank you", "thank you"]
