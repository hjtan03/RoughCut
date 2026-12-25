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
from dataclasses import asdict, dataclass, field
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
class Transcript:
    words: list[Word] = field(default_factory=list)
    segments: list[list[int]] = field(default_factory=list)  # indices into words, per ASR segment
    language: str | None = None
    backend: str = "none"
    model: str = ""

    def to_dict(self) -> dict:
        return {"language": self.language, "backend": self.backend, "model": self.model,
                "words": [[round(w.start, 3), round(w.end, 3), w.text, round(w.prob, 3)] for w in self.words],
                "segments": self.segments}

    @classmethod
    def from_dict(cls, d: dict) -> "Transcript":
        words = [Word(text=w[2], start=float(w[0]), end=float(w[1]), prob=float(w[3]) if len(w) > 3 else 1.0)
                 for w in d.get("words", [])]
        return cls(words=words, segments=d.get("segments", []), language=d.get("language"),
                   backend=d.get("backend", "none"), model=d.get("model", ""))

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
        str(wav), language=settings.whisper_language, word_timestamps=True,
        initial_prompt=_prompt(settings), condition_on_previous_text=False,
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 200},
    )
    t = Transcript(language=info.language, backend="faster-whisper", model=settings.whisper_model)
    for seg in segments:
        if getattr(seg, "no_speech_prob", 0) > 0.7 and getattr(seg, "avg_logprob", 0) < -0.8:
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


_FW_CACHE: dict = {}


def _fw_model(name: str, device: str, compute: str):
    from faster_whisper import WhisperModel  # type: ignore

    key = (name, device, compute)
    if key not in _FW_CACHE:
        _FW_CACHE[key] = WhisperModel(name, device=device, compute_type=compute)
    return _FW_CACHE[key]


def _mlx(wav: Path, settings: Settings) -> Transcript:
    import mlx_whisper  # type: ignore

    repo = settings.whisper_model
    if "/" not in repo:
        repo = f"mlx-community/whisper-{repo}"
    result = mlx_whisper.transcribe(
        str(wav), path_or_hf_repo=repo, word_timestamps=True, language=settings.whisper_language,
        initial_prompt=_prompt(settings), condition_on_previous_text=False,
    )
    t = Transcript(language=result.get("language"), backend="mlx", model=repo)
    for seg in result.get("segments", []):
        if seg.get("no_speech_prob", 0) > 0.7 and seg.get("avg_logprob", 0) < -0.8:
            continue
        idx = []
        for w in seg.get("words", []) or []:
            text = str(w.get("word", "")).strip()
            if text:
                idx.append(len(t.words))
                t.words.append(Word(text=text, start=float(w["start"]), end=float(w["end"]),
                                    prob=float(w.get("probability", 1.0))))
        if idx:
            t.segments.append(idx)
    return t


def sidecar_path(video: Path) -> Path:
    return video.with_name(video.name + ".words.json")


def _sidecar(video: Path) -> Transcript:
    p = sidecar_path(video)
    if not p.is_file():
        return Transcript(backend="sidecar")
    t = Transcript.from_dict(json.loads(p.read_text()))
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
    """Drop likely hallucinations: low-confidence words with no voice activity under them,
    and runs of an identical segment repeated 3+ times (a Whisper loop)."""
    if not t.words:
        return t

    def has_voice(w: Word) -> bool:
        return any(s < w.end + 0.15 and w.start - 0.15 < e for s, e in vad_speech)

    keep = [not (w.prob < 0.35 and not has_voice(w)) for w in t.words]
    seg_texts = [normalize(" ".join(t.words[i].text for i in seg)) for seg in t.segments]
    for k in range(2, len(seg_texts)):
        if seg_texts[k] and seg_texts[k] == seg_texts[k - 1] == seg_texts[k - 2]:
            for i in t.segments[k]:
                keep[i] = False
    remap = {}
    words = []
    for i, w in enumerate(t.words):
        if keep[i]:
            remap[i] = len(words)
            words.append(w)
    segments = [[remap[i] for i in seg if i in remap] for seg in t.segments]
    return Transcript(words=words, segments=[s for s in segments if s], language=t.language,
                      backend=t.backend, model=t.model)


_PUNCT = re.compile(r"[^\w\s']")


def _unspaced(ch: str) -> bool:
    """A character of a script written without spaces between words (Japanese, Chinese, Thai…)."""
    o = ord(ch)
    return (0x3000 <= o <= 0x30FF or 0x3400 <= o <= 0x4DBF or 0x4E00 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF
            or 0xFF00 <= o <= 0xFFEF or 0x0E00 <= o <= 0x0E7F or 0x20000 <= o <= 0x2FA1F)


def join_words(texts) -> str:
    """Words as a line of text: a space between them, except inside Japanese / Chinese / Thai,
    where the recogniser's pieces are parts of words and the script has no spaces."""
    out = ""
    for text in texts:
        text = text.strip()
        if not text:
            continue
        if out and not (_unspaced(out[-1]) and _unspaced(text[0])):
            out += " "
        out += text
    return out


def normalize(text: str) -> str:
    return " ".join(_PUNCT.sub(" ", text).lower().split())


def as_dict_list(words: list[Word]) -> list[dict]:
    return [asdict(w) for w in words]
