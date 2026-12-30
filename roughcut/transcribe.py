"""Speech-to-text with word timestamps. Runs locally; pick a backend:

- `mlx`            mlx-whisper on Apple Silicon GPU (fastest on a Mac)
- `faster-whisper` CTranslate2 on CPU/CUDA
- `sidecar`        read `<video>.words.json` next to the file (bring your own transcript)
- `none`           skip (b-roll-only projects)

Whisper is told to keep disfluencies ("um", "uh") via its initial prompt;
otherwise it writes clean text and the filler words can't be found.
"""

from __future__ import annotations

import json
import logging
import platform
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .config import DISFLUENCY_PROMPT, Settings

log = logging.getLogger("roughcut")


@dataclass
class Word:
    text: str
    start: float
    end: float
    prob: float = 1.0


@dataclass
class Dropped:
    """A line (or word) the recogniser wrote that is not in the transcript, and why. Kept so that
    real speech the voice detector missed can be found by eye: see footage.md."""

    start: float
    end: float
    text: str
    reason: str


NO_VOICE = "no voice heard there"
UNSURE = "low confidence and no voice heard there"
REPEATED = "the same line three times or more"
NOT_SPEECH = "the recogniser itself took it for non-speech"


@dataclass
class Transcript:
    words: list[Word] = field(default_factory=list)
    segments: list[list[int]] = field(default_factory=list)  # indices into words, per ASR segment
    language: str | None = None
    backend: str = "none"
    model: str = ""
    refit: int = 0  # version of refit_words() already applied to the word times (0 = not yet)
    dropped: list[Dropped] | None = field(default_factory=list)  # None = made before this was recorded

    def to_dict(self) -> dict:
        return {
            "language": self.language,
            "backend": self.backend,
            "model": self.model,
            "refit": self.refit,
            "words": [[round(w.start, 3), round(w.end, 3), w.text, round(w.prob, 3)] for w in self.words],
            "segments": self.segments,
            **(
                {}
                if self.dropped is None
                else {"dropped": [[round(d.start, 3), round(d.end, 3), d.text, d.reason] for d in self.dropped]}
            ),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Transcript:
        words = [
            Word(text=w[2], start=float(w[0]), end=float(w[1]), prob=float(w[3]) if len(w) > 3 else 1.0)
            for w in d.get("words", [])
        ]
        return cls(
            words=words,
            segments=d.get("segments", []),
            language=d.get("language"),
            backend=d.get("backend", "none"),
            model=d.get("model", ""),
            refit=int(d.get("refit", 0) or 0),
            dropped=[Dropped(float(x[0]), float(x[1]), str(x[2]), str(x[3])) for x in d["dropped"]]
            if "dropped" in d
            else None,
        )

    @property
    def spans(self) -> list[tuple[float, float]]:
        return [(w.start, w.end) for w in self.words]


class TranscriberUnavailable(RuntimeError):
    pass


def pick_backend(settings: Settings) -> str:
    want = settings.transcriber
    if want != "auto":
        return want
    if platform.system() == "Darwin" and platform.machine() == "arm64" and _importable("mlx_whisper"):
        return "mlx"
    if _importable("faster_whisper"):
        return "faster-whisper"
    return "missing"


BACKENDS = {"mlx": "mlx_whisper", "faster-whisper": "faster_whisper", "sidecar": None, "none": None}


def check_backend(settings: Settings) -> str:
    """The backend that will transcribe, or TranscriberUnavailable with what to do about it. Asked
    once before any clip is touched: a wrong name or a missing package is not one clip's problem."""
    backend = pick_backend(settings)
    if backend == "missing":
        raise TranscriberUnavailable(
            "No transcription backend installed. On Apple Silicon: `pip install 'roughcut[mlx]'`; "
            "otherwise `pip install 'roughcut[whisper]'`. Or run with --no-transcribe."
        )
    if backend not in BACKENDS:
        raise TranscriberUnavailable(
            f'transcriber = "{backend}" in roughcut.toml is not a transcriber. Use one of: auto, '
            + ", ".join(BACKENDS)
            + "."
        )
    module = BACKENDS[backend]
    if module and not _importable(module):
        extra = "mlx" if backend == "mlx" else "whisper"
        raise TranscriberUnavailable(
            f'transcriber = "{backend}" in roughcut.toml, but {module} is not installed: '
            f"`pip install 'roughcut[{extra}]'`, or set transcriber = \"auto\"."
        )
    return backend


def _importable(mod: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(mod) is not None


def transcribe(wav: Path, video: Path, settings: Settings) -> Transcript:
    backend = pick_backend(settings)
    if backend == "none":
        return Transcript(backend="none")
    if backend == "sidecar":
        return _sidecar(video)
    if backend == "mlx":
        return _mlx(wav, settings)
    if backend == "faster-whisper":
        return _faster_whisper(wav, settings)
    raise TranscriberUnavailable(
        "No transcription backend installed. On Apple Silicon run `pip install 'roughcut[mlx]'`; "
        "elsewhere `pip install 'roughcut[whisper]'`. Or set transcriber = \"none\" in roughcut.toml."
    )


def _prompt(settings: Settings) -> str | None:
    return DISFLUENCY_PROMPT if settings.keep_disfluencies else None


def _faster_whisper(wav: Path, settings: Settings) -> Transcript:
    model = _fw_model(settings.whisper_model, settings.whisper_device, settings.whisper_compute_type)
    segments, info = model.transcribe(
        str(wav),
        language=settings.whisper_language,
        word_timestamps=True,
        initial_prompt=_prompt(settings),
        condition_on_previous_text=False,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 200},
    )
    t = Transcript(language=info.language, backend="faster-whisper", model=settings.whisper_model)
    for seg in segments:
        if getattr(seg, "no_speech_prob", 0) > 0.7 and getattr(seg, "avg_logprob", 0) < -0.8:
            _note_non_speech(t, [(w.word, w.start, w.end) for w in seg.words or []])
            continue
        idx = []
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                idx.append(len(t.words))
                t.words.append(Word(text=text, start=float(w.start), end=float(w.end), prob=float(w.probability)))
        if idx:
            t.segments.append(idx)
    return t


def _note_non_speech(t: Transcript, words: list[tuple[str, float, float]]) -> None:
    """Remember a segment left out because the recogniser rated it as non-speech."""
    text = join_words(str(w).strip() for w, _s, _e in words if str(w).strip())
    if text and t.dropped is not None:
        t.dropped.append(Dropped(float(words[0][1]), float(words[-1][2]), text, NOT_SPEECH))


_FW_CACHE: dict = {}


@contextmanager
def _quiet_load(backend: str, model: str) -> Iterator[None]:
    """No download bars while a model that is already on this machine is opened: Hugging Face draws
    them even when there is nothing to fetch. A real first download (1.6 GB) still shows its progress."""
    from .doctor import model_cached

    if not model_cached(backend, model)[1]:
        log.info("downloading the Whisper model %s (once)", model)
        yield
        return
    try:
        from huggingface_hub.utils import are_progress_bars_disabled, disable_progress_bars, enable_progress_bars
    except ImportError:
        yield
        return
    was_off = are_progress_bars_disabled()
    disable_progress_bars()
    try:
        yield
    finally:
        if not was_off:
            enable_progress_bars()


def _fw_model(name: str, device: str, compute: str):
    from faster_whisper import WhisperModel

    key = (name, device, compute)
    if key not in _FW_CACHE:
        with _quiet_load("faster-whisper", name):
            _FW_CACHE[key] = WhisperModel(name, device=device, compute_type=compute)
    return _FW_CACHE[key]


def _mlx(wav: Path, settings: Settings) -> Transcript:
    import mlx_whisper

    repo = settings.whisper_model
    if "/" not in repo:
        repo = f"mlx-community/whisper-{repo}"
    with _quiet_load("mlx", repo):
        result = mlx_whisper.transcribe(
            str(wav),
            path_or_hf_repo=repo,
            word_timestamps=True,
            language=settings.whisper_language,
            initial_prompt=_prompt(settings),
            condition_on_previous_text=False,
        )
    t = Transcript(language=result.get("language"), backend="mlx", model=repo)
    for seg in result.get("segments", []):
        if seg.get("no_speech_prob", 0) > 0.7 and seg.get("avg_logprob", 0) < -0.8:
            _note_non_speech(t, [(w.get("word", ""), w["start"], w["end"]) for w in seg.get("words", []) or []])
            continue
        idx = []
        for w in seg.get("words", []) or []:
            text = str(w.get("word", "")).strip()
            if text:
                idx.append(len(t.words))
                t.words.append(
                    Word(text=text, start=float(w["start"]), end=float(w["end"]), prob=float(w.get("probability", 1.0)))
                )
        if idx:
            t.segments.append(idx)
    return t


def sidecar_path(video: Path) -> Path:
    return video.with_name(video.name + ".words.json")


def _sidecar(video: Path) -> Transcript:
    p = sidecar_path(video)
    if not p.is_file():
        return Transcript(backend="sidecar")
    try:
        t = Transcript.from_dict(json.loads(p.read_text()))
        assert all(isinstance(w.text, str) for w in t.words)
    except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError, AssertionError) as e:
        raise ValueError(
            f"{p.name} is not a transcript RoughCut can read ({type(e).__name__}: {e}). It needs "
            '{"words": [[start, end, "text"], ...]} with times in seconds'
        ) from e
    t.backend = "sidecar"
    if not t.segments and t.words:
        t.segments = _segments_by_gap(t.words, 0.8)
    return t


def _segments_by_gap(words: list[Word], gap: float) -> list[list[int]]:
    segs: list[list[int]] = []
    for i, w in enumerate(words):
        if not segs or w.start - words[i - 1].end > gap:
            segs.append([i])
        else:
            segs[-1].append(i)
    return segs


def clean(t: Transcript, vad_speech: list[tuple[float, float]]) -> Transcript:
    """Drop likely hallucinations: low-confidence words with no voice activity under them, whole
    lines with no voice activity under any of their words, and runs of an identical segment
    repeated 3+ times (a Whisper loop).

    The second kind is the recogniser filling a silence with what silences in its training data
    were captioned with ("you.", "Thank you.", "Bye."). It reports those with full confidence
    (0.998 measured), so confidence cannot be the test; that nobody made a sound can.

    Everything dropped is listed in `dropped` with its time, text and reason."""
    if not t.words:
        return t

    def has_voice(w: Word) -> bool:
        return any(s < w.end + 0.15 and w.start - 0.15 < e for s, e in vad_speech)

    voiced = [has_voice(w) for w in t.words]
    why = ["" if voiced[i] or w.prob >= 0.35 else UNSURE for i, w in enumerate(t.words)]
    # A sidecar transcript was written by a person or another tool, not guessed by a recogniser:
    # its lines are taken as given.
    for seg in t.segments if t.backend != "sidecar" else []:
        if seg and not any(voiced[i] for i in seg):
            for i in seg:
                why[i] = NO_VOICE
    seg_texts = [normalize(" ".join(t.words[i].text for i in seg)) for seg in t.segments]
    for k in range(2, len(seg_texts)):
        if seg_texts[k] and seg_texts[k] == seg_texts[k - 1] == seg_texts[k - 2]:
            for i in t.segments[k]:
                why[i] = why[i] or REPEATED
    remap: dict[int, int] = {}
    words: list[Word] = []
    for i, w in enumerate(t.words):
        if not why[i]:
            remap[i] = len(words)
            words.append(w)
    segments = [[remap[i] for i in seg if i in remap] for seg in t.segments]
    dropped = sorted((t.dropped or []) + _dropped_lines(t, why), key=lambda d: (d.start, d.end))
    return Transcript(
        words=words,
        segments=[s for s in segments if s],
        language=t.language,
        backend=t.backend,
        model=t.model,
        dropped=dropped,
    )


def _dropped_lines(t: Transcript, why: list[str]) -> list[Dropped]:
    """The words with a reason in `why`, joined into runs of the same line and the same reason."""
    seg_of = {i: k for k, seg in enumerate(t.segments) for i in seg}
    out: list[Dropped] = []
    run: list[int] = []

    def close() -> None:
        if run:
            ws = [t.words[i] for i in run]
            out.append(Dropped(ws[0].start, ws[-1].end, join_words(w.text for w in ws), why[run[0]]))
            run.clear()

    for i in range(len(t.words)):
        if not why[i] or (run and (why[run[-1]] != why[i] or seg_of.get(run[-1]) != seg_of.get(i))):
            close()
        if why[i]:
            run.append(i)
    close()
    return out


REFIT_VERSION = 1
REFIT_MIN_SILENCE = 0.30  # a silence this long inside one word is a pause, not part of the word
REFIT_MIN_SOUND = 0.06  # less than this cannot be a word


def refit_words(t: Transcript, feat) -> list[tuple[Word, float, float]]:
    """Pull word times off silence they were stretched over. Returns [(word, old start, old end)].

    Whisper's word times come from aligning text to audio, and the alignment has to put every
    moment somewhere: a pause between two words ends up inside one of them, nearly always the
    later one (its start is dragged back over the pause). "but [1.3 s pause] too much" comes out
    as a 1.6 s "too". Nothing that works word by word, such as pause removal, can see that pause.

    A word that contains a real silence of 0.3 s or more is shrunk to the part where something
    sounds: the last such part (the usual case, above), or the longest one if the last is too
    short to be a word. Words without such a silence, and words with no sound under them at
    all, are left exactly as they are.
    """
    changed: list[tuple[Word, float, float]] = []
    if t.refit >= REFIT_VERSION:
        return changed
    t.refit = REFIT_VERSION
    if feat is None or not feat.n:
        return changed
    for w in t.words:
        pauses = feat.silent_runs(w.start, w.end, REFIT_MIN_SILENCE)
        if not pauses:
            continue
        sounding, cursor = [], w.start
        for a, b in pauses:
            if a - cursor >= REFIT_MIN_SOUND:
                sounding.append((cursor, a))
            cursor = b
        if w.end - cursor >= REFIT_MIN_SOUND:
            sounding.append((cursor, w.end))
        if not sounding:
            continue
        a, b = sounding[-1] if sounding[-1][1] >= w.end - 1e-6 else max(sounding, key=lambda p: p[1] - p[0])
        a, b = round(max(w.start, a), 3), round(min(w.end, b), 3)
        if (a, b) != (w.start, w.end):
            changed.append((w, w.start, w.end))
            w.start, w.end = a, b
    return changed


_PUNCT = re.compile(r"[^\w\s']")


def _unspaced(ch: str) -> bool:
    """A character of a script written without spaces between words (Japanese, Chinese, Thai…)."""
    o = ord(ch)
    return (
        0x3000 <= o <= 0x30FF
        or 0x3400 <= o <= 0x4DBF
        or 0x4E00 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0xFF00 <= o <= 0xFFEF
        or 0x0E00 <= o <= 0x0E7F
        or 0x20000 <= o <= 0x2FA1F
    )


def join_words(texts) -> str:
    """Words as a line of text: a space between them, except inside Japanese / Chinese / Thai,
    where the recogniser's pieces are parts of words and the script has no spaces, and inside a
    number it wrote in two pieces ("20" ",000")."""
    out = ""
    for text in texts:
        text = text.strip()
        if not text:
            continue
        number = out[-1:].isdigit() and len(text) > 1 and text[0] in ",." and text[1].isdigit()
        if out and not number and not (_unspaced(out[-1]) and _unspaced(text[0])):
            out += " "
        out += text
    return out


def normalize(text: str) -> str:
    return " ".join(_PUNCT.sub(" ", text).lower().split())


_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_MONEY = {"$": "dollars", "¥": "yen", "€": "euros", "£": "pounds"}
_NUMBER = re.compile(r"([$¥€£]?)(\d[\d,]*)(?:\.(\d+))?(%?)")


def number_words(n: int) -> list[str]:
    """`n` as it is said: 3000 -> three thousand, 450 -> four hundred fifty (no "and")."""
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        return [_TENS[n // 10 - 2]] + ([_ONES[n % 10]] if n % 10 else [])
    if n < 1000:
        return [_ONES[n // 100], "hundred"] + (number_words(n % 100) if n % 100 else [])
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return number_words(n // size) + [name] + (number_words(n % size) if n % size else [])
    return []


def spoken_tokens(text: str) -> list[str]:
    """The words of `text` as they are said aloud, for comparing what was written with what a
    recogniser heard: it writes "3,000", "9%" and "$20" where the script says "three thousand",
    "nine percent" and "twenty dollars". Numbers become words on both sides, and the "and" inside a
    number ("four hundred and fifty") is dropped."""

    def said(m: re.Match[str]) -> str:
        money, whole, decimals, percent = m.groups()
        words = number_words(int(whole.replace(",", "")))
        if decimals:
            words += ["point"] + [_ONES[int(d)] for d in decimals]
        return " " + " ".join(words + ([_MONEY[money]] if money else []) + (["percent"] if percent else [])) + " "

    tokens = normalize(_NUMBER.sub(said, text)).split()
    sizes = {"hundred", "thousand", "million", "billion"}
    counting = set(_ONES) | set(_TENS)
    return [
        t
        for i, t in enumerate(tokens)
        if not (t == "and" and 0 < i < len(tokens) - 1 and tokens[i - 1] in sizes and tokens[i + 1] in counting)
    ]
