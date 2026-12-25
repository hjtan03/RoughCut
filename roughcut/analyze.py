"""Per-source analysis, cached by file identity so it only ever runs once per file.

Cache layout (workspace/.cache/<source key>/):
    audio16k.wav     mono analysis audio
    audio.npz        10 ms voice/total energy + VAD
    transcript.json  words with timestamps + confidence
    proxy.mp4        small H.264 proxy (sheets, previews, fast seeking)
    picture.npz      per-frame luma / motion / histogram distance
    analysis.json    summary: shots, speech, loud events, parameters used
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from . import audio as audio_mod
from . import media, shots as shots_mod, transcribe as tr
from .config import Settings
from .project import Project, Source
from .shots import Shot

log = logging.getLogger("roughcut")

ANALYSIS_VERSION = 4


@dataclass
class Analysis:
    duration: float
    transcript: tr.Transcript = field(default_factory=tr.Transcript)
    speech: list[tuple[float, float]] = field(default_factory=list)   # VAD speech runs
    loud: list[tuple[float, float, float]] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    speech_level: float = -30.0
    hums: list[tuple[float, float, float]] = field(default_factory=list)   # steady voiced stretches (start, end, Hz)
    params: dict = field(default_factory=dict)

    @property
    def words(self) -> list[tr.Word]:
        return self.transcript.words

    @property
    def speech_ratio(self) -> float:
        if self.duration <= 0:
            return 0.0
        covered = 0.0
        last_end = -1.0
        for w in self.words:
            s, e = max(w.start, last_end), w.end
            if e > s:
                covered += e - s
            last_end = max(last_end, w.end)
        return covered / self.duration

    @property
    def cut_times(self) -> list[float]:
        return [s.start for s in self.shots[1:]]

    def shot_at(self, t: float) -> Shot | None:
        for s in self.shots:
            if s.start <= t < s.end:
                return s
        return self.shots[-1] if self.shots and t >= self.shots[-1].end else None

    def words_in(self, a: float, b: float) -> list[tr.Word]:
        return [w for w in self.words if w.end > a and w.start < b]

    def to_dict(self) -> dict:
        return {
            "version": ANALYSIS_VERSION, "duration": self.duration, "speech": self.speech,
            "loud": self.loud, "shots": [s.to_list() for s in self.shots],
            "speech_level": self.speech_level, "hums": self.hums, "params": self.params,
        }


class SourceCache:
    def __init__(self, project: Project, src: Source):
        self.src = src
        self.dir = project.cache_dir(src)

    def p(self, name: str) -> Path:
        return self.dir / name

    @property
    def proxy(self) -> Path | None:
        p = self.p("proxy.mp4")
        return p if p.is_file() else None


def _transcript_params(s: Settings) -> dict:
    return {"transcriber": tr.pick_backend(s), "model": s.whisper_model, "lang": s.whisper_language,
            "disfluency": s.keep_disfluencies}


def _old_meta(cache: "SourceCache", force: bool) -> dict:
    meta_path = cache.p("analysis.json")
    old = json.loads(meta_path.read_text()) if meta_path.is_file() and not force else {}
    return old if old.get("version") == ANALYSIS_VERSION else {}


def stage_audio(project: Project, src: Source, force: bool = False) -> audio_mod.AudioFeatures:
    cache = SourceCache(project, src)
    if not src.info.has_audio:
        return audio_mod.silent_features(src.info.duration)
    wav = cache.p("audio16k.wav")
    if not wav.is_file() or force:
        log.info("  %s: extracting audio", src.id)
        media.extract_audio(Path(src.path), wav)
    npz = cache.p("audio.npz")
    if npz.is_file() and not force:
        return audio_mod.load(npz)
    feat = audio_mod.analyze_wav(wav)
    audio_mod.save(feat, npz)
    return feat


def stage_transcript(project: Project, src: Source, feat: audio_mod.AudioFeatures, old_params: dict,
                     force: bool = False, transcribe: bool = True) -> tuple[tr.Transcript, dict | None]:
    """Returns the transcript and the params to record (None = nothing new computed)."""
    s = project.workspace.settings
    cache = SourceCache(project, src)
    tjson = cache.p("transcript.json")
    want = _transcript_params(s)
    vad_speech = audio_mod.intervals(feat.vad, min_len_s=0.2, merge_gap_s=0.3)
    speech_seconds = sum(e - b for b, e in vad_speech)
    if not src.info.has_audio or not transcribe or s.transcriber == "none":
        if tjson.is_file() and not force:
            return tr.Transcript.from_dict(json.loads(tjson.read_text())), None
        return tr.Transcript(), None
    if tjson.is_file() and not force and old_params.get("transcript") == want:
        transcript = tr.Transcript.from_dict(json.loads(tjson.read_text()))
        if transcript.refit < tr.REFIT_VERSION:
            # Transcribed before word times were re-fitted to the audio: do that now, no re-transcription.
            _refit(src, transcript, feat)
            tjson.write_text(json.dumps(transcript.to_dict()))
        return transcript, None
    if want["transcriber"] == "sidecar" and not tr.sidecar_path(Path(src.path)).is_file():
        transcript = tr.Transcript(backend="sidecar")
    elif speech_seconds < 0.5 and want["transcriber"] != "sidecar":
        transcript = tr.Transcript(backend="skipped-no-speech")
    else:
        log.info("  %s: transcribing %.0f s of speech (%s)", src.id, speech_seconds, want["transcriber"])
        transcript = tr.clean(tr.transcribe(cache.p("audio16k.wav"), Path(src.path), s), vad_speech)
    _refit(src, transcript, feat)
    tjson.write_text(json.dumps(transcript.to_dict()))
    return transcript, want


def _refit(src: Source, transcript: tr.Transcript, feat: audio_mod.AudioFeatures) -> None:
    for w, start, end in tr.refit_words(transcript, feat):
        log.info("  %s: \"%s\" %.2f–%.2f s held %.1f s of silence; now %.2f–%.2f s", src.id, w.text, start, end,
                 (end - start) - (w.end - w.start), w.start, w.end)


def stage_picture(project: Project, src: Source, old: dict, force: bool = False,
                  proxy: bool = True) -> tuple[list[Shot], dict | None]:
    s = project.workspace.settings
    cache = SourceCache(project, src)
    info = src.info
    if not info.has_video:
        return [Shot(0.0, info.duration, 0.0, 0.0)], None
    if proxy and (cache.proxy is None or force):
        log.info("  %s: making %dp proxy", src.id, s.proxy_height)
        media.make_proxy(Path(src.path), cache.p("proxy.mp4"), s.proxy_height, s.video_encoder)
    pic_params = {"cut_threshold": s.cut_threshold}
    pnpz = cache.p("picture.npz")
    if pnpz.is_file() and not force and old.get("params", {}).get("picture") == pic_params and old.get("shots"):
        return [Shot.from_list(v) for v in old["shots"]], None
    log.info("  %s: finding camera cuts", src.id)
    decode_from = cache.proxy or Path(src.path)
    shots, stats = shots_mod.analyze_picture(decode_from, info.fps, info.duration, s.cut_threshold)
    shots_mod.save_stats(stats, pnpz)
    return shots, pic_params


def measure_hums(project: Project, src: Source, feat: audio_mod.AudioFeatures) -> list[tuple[float, float, float]]:
    """Steady voiced stretches in a source ("ummm"), from its cached analysis audio."""
    wav = SourceCache(project, src).p("audio16k.wav")
    if not src.info.has_audio or not wav.is_file():
        return []
    return audio_mod.find_hums(audio_mod.read_wav(wav), feat)


def finalize(project: Project, src: Source, feat: audio_mod.AudioFeatures, transcript: tr.Transcript,
             shots: list[Shot], params: dict) -> Analysis:
    analysis = Analysis(
        duration=src.info.duration, transcript=transcript,
        speech=audio_mod.intervals(feat.vad, min_len_s=0.2, merge_gap_s=0.3),
        loud=audio_mod.loud_events(feat, transcript.spans) if src.info.has_audio else [],
        shots=shots, speech_level=round(feat.speech_level(), 1), hums=measure_hums(project, src, feat), params=params,
    )
    SourceCache(project, src).p("analysis.json").write_text(json.dumps(analysis.to_dict()))
    return analysis


def ingest_source(project: Project, src: Source, *, force: bool = False, transcribe: bool = True,
                  proxy: bool = True) -> Analysis:
    """All stages for one source, in order (see pipeline.ingest for the parallel version)."""
    old = _old_meta(SourceCache(project, src), force)
    params = dict(old.get("params", {}))
    feat = stage_audio(project, src, force)
    transcript, tp = stage_transcript(project, src, feat, params, force, transcribe)
    shots, pp = stage_picture(project, src, old, force, proxy)
    if tp is not None:
        params["transcript"] = tp
    if pp is not None:
        params["picture"] = pp
    return finalize(project, src, feat, transcript, shots, params)


def load_analysis(project: Project, src: Source) -> Analysis:
    cache = SourceCache(project, src)
    meta = cache.p("analysis.json")
    if not meta.is_file():
        raise FileNotFoundError(f"{src.id} ({src.name}) has not been analysed yet. Run `roughcut ingest {project.name}`.")
    d = json.loads(meta.read_text())
    if d.get("version") != ANALYSIS_VERSION:
        raise FileNotFoundError(f"{src.id}: analysis is from an older RoughCut. Run `roughcut ingest {project.name}`.")
    tjson = cache.p("transcript.json")
    transcript = tr.Transcript.from_dict(json.loads(tjson.read_text())) if tjson.is_file() else tr.Transcript()
    if "hums" not in d:
        # Analysed before steady voiced stretches were looked for: add them from the cached audio.
        d["hums"] = measure_hums(project, src, load_audio(project, src))
        meta.write_text(json.dumps(d))
    return Analysis(
        duration=d["duration"], transcript=transcript,
        speech=[tuple(x) for x in d.get("speech", [])], loud=[tuple(x) for x in d.get("loud", [])],
        shots=[Shot.from_list(v) for v in d.get("shots", [])], speech_level=d.get("speech_level", -30.0),
        hums=[tuple(x) for x in d.get("hums", [])], params=d.get("params", {}),
    )


def load_audio(project: Project, src: Source) -> audio_mod.AudioFeatures:
    npz = SourceCache(project, src).p("audio.npz")
    if npz.is_file():
        return audio_mod.load(npz)
    return audio_mod.silent_features(src.info.duration)
