from __future__ import annotations

import json
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from roughcut import media as media_mod
from roughcut.analyze import ANALYSIS_VERSION, Analysis, SourceCache
from roughcut.audio import AudioFeatures
from roughcut.config import Settings, Workspace
from roughcut.media import MediaInfo
from roughcut.project import Project, Source
from roughcut.shots import Shot
from roughcut.transcribe import Transcript, Word

ROOT = Path(__file__).resolve().parents[1]


def media_info(duration=30.0, rate="30000/1001", w=1920, h=1080, tc_frames=0, has_audio=True, path="/x/a.mov"):
    return MediaInfo(
        path=path,
        duration=duration,
        rate=rate,
        rate_measured=float(Fraction(rate)),
        variable_rate=False,
        width=w,
        height=h,
        rotation=0,
        has_video=True,
        has_audio=has_audio,
        audio_channels=2,
        audio_rate=48000,
        timecode=None,
        tc_frames=tc_frames,
        creation_time=None,
        codec="h264",
        size=1,
        mtime=0.0,
    )


def words_from(spec: list[tuple[float, float, str]], prob=0.95) -> list[Word]:
    return [Word(text=t, start=s, end=e, prob=prob) for s, e, t in spec]


def features(
    duration: float,
    speech: list[tuple[float, float]],
    loud: list[tuple[float, float]] = (),
    speech_db=-20.0,
    quiet_db=-60.0,
) -> AudioFeatures:
    n = int(round(duration / 0.01))
    voice = np.full(n, quiet_db, np.float32)
    total = np.full(n, quiet_db, np.float32)
    vad = np.zeros(n, bool)
    for s, e in speech:
        voice[int(s * 100) : int(e * 100)] = speech_db
        total[int(s * 100) : int(e * 100)] = speech_db
        vad[int(s * 100) : int(e * 100)] = True
    for s, e in loud:
        total[int(s * 100) : int(e * 100)] = speech_db + 4
        voice[int(s * 100) : int(e * 100)] = speech_db - 2
    return AudioFeatures(voice_db=voice, total_db=total, vad=vad, duration=duration)


class FakeProject:
    """A Project with in-memory analysis, for build tests without media files."""

    def __init__(self, tmp: Path, settings: Settings | None = None):
        ws = Workspace(root=tmp, settings=settings or Settings())
        self.project = Project(name="t", root=tmp / "projects" / "t", workspace=ws)
        self.analyses: dict[str, Analysis] = {}
        self.audio: dict[str, AudioFeatures] = {}

    def add(
        self,
        sid: str,
        duration: float,
        words: list[Word],
        cuts: list[float] = (),
        rate="30000/1001",
        loud: list[tuple[float, float]] = (),
        speech_spans=None,
        tc_frames=0,
    ) -> Source:
        info = media_info(duration=duration, rate=rate, tc_frames=tc_frames, path=f"/x/{sid}.mov")
        src = Source(id=sid, path=info.path, info=info)
        self.project.sources.append(src)
        bounds = [0.0, *cuts, duration]
        shots = [Shot(a, b, 100.0, 3.0) for a, b in zip(bounds, bounds[1:])]
        spans = speech_spans if speech_spans is not None else [(w.start, w.end) for w in words]
        t = Transcript(words=words, segments=[list(range(len(words)))] if words else [])
        self.analyses[sid] = Analysis(
            duration=duration,
            transcript=t,
            speech=spans,
            loud=[(s, e, -10.0) for s, e in loud],
            shots=shots,
            speech_level=-20.0,
        )
        self.audio[sid] = features(duration, spans, loud)
        return src

    def builder(self, plan_dict: dict):
        from roughcut.build import Builder
        from roughcut.plan import Plan

        b = Builder(self.project, Plan.from_dict(plan_dict))
        b._analysis = self.analyses
        b._audio = self.audio
        return b


@pytest.fixture
def fake(tmp_path):
    return FakeProject(tmp_path)


@pytest.fixture
def ready(fake, monkeypatch):
    """One analysed clip, notes written, nothing planned yet."""
    fake.add("C001", 10.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    proj = fake.project
    monkeypatch.setattr(media_mod, "discover", lambda paths, skip=(): [])
    for s in proj.sources:
        s.missing = s.changed = False
        meta = SourceCache(proj, s).p("analysis.json")
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"version": ANALYSIS_VERSION}))
    proj.analysis_dir.mkdir(parents=True, exist_ok=True)
    (proj.analysis_dir / "footage.md").write_text("notes")
    return fake


def _can_make_footage() -> bool:
    return bool(shutil.which("ffmpeg") and (shutil.which("say") or shutil.which("espeak-ng")))


@pytest.fixture(scope="session")
def footage(tmp_path_factory):
    if not _can_make_footage():
        pytest.skip("needs ffmpeg and macOS `say` or espeak-ng")
    out = tmp_path_factory.mktemp("footage")
    subprocess.run(
        [sys.executable, str(ROOT / "samples" / "make_test_footage.py"), str(out)], check=True, capture_output=True
    )
    return out
