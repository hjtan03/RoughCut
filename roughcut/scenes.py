"""Scenes: clips that were shot in one place at one time.

Clips are put in capture order and a new scene starts when the camera was off for a while, or when
it moved (for clips that carry a GPS position: iPhones always, DJI and Android when they have a
fix). Nothing is looked up on the internet: a scene is called "Scene 3, 35.66N 139.70E" until
someone names it (`roughcut scenes <project> --name 3 "Shibuya crossing"`).

Capture times come from each file's own clock. Two cameras whose clocks disagree (one left on home
time) will interleave wrongly; within one camera only differences matter, so an offset is harmless.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import media
from .project import Project, Source

NAMES_FILE = "scenes.json"


@dataclass
class Scene:
    number: int
    clips: list[Source] = field(default_factory=list)
    start: datetime | None = None
    end: datetime | None = None
    position: list[float] | None = None  # mean [lat, lon] of the clips that have one
    given_name: str = ""
    why: str = ""  # what started it: "first clip", "47 min later", "1.2 km away"

    @property
    def placeholder(self) -> str:
        return f"Scene {self.number}" + (f", {coords(self.position)}" if self.position else "")

    @property
    def name(self) -> str:
        return self.given_name or self.placeholder

    @property
    def seconds(self) -> float:
        return sum(s.info.duration for s in self.clips)

    @property
    def clip_range(self) -> str:
        ids = [s.id for s in self.clips]
        return ids[0] if len(ids) == 1 else f"{ids[0]}–{ids[-1]}"


def coords(pos: list[float]) -> str:
    lat, lon = pos[0], pos[1]
    return f"{abs(lat):.2f}{'N' if lat >= 0 else 'S'} {abs(lon):.2f}{'E' if lon >= 0 else 'W'}"


def metres(a: list[float], b: list[float]) -> float:
    """Great-circle distance between two [lat, lon] points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(h)))


def _when(src: Source) -> datetime | None:
    try:
        dt = datetime.fromisoformat(src.info.creation_time) if src.info.creation_time else None
    except ValueError:
        return None
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _distance_text(m: float) -> str:
    return f"{m / 1000:.1f} km away" if m >= 1000 else f"{round(m / 10) * 10:.0f} m away"


def _gap_text(seconds: float) -> str:
    if seconds >= 36 * 3600:
        return f"{seconds / 86400:.0f} days later"
    if seconds >= 5400:
        return f"{seconds / 3600:.1f} h later"
    return f"{seconds / 60:.0f} min later"


def cluster(sources: list[Source], gap_minutes: float = 20.0, distance_m: float = 400.0) -> list[Scene]:
    """Group clips into scenes. In capture order, a clip starts a new scene when it began more than
    `gap_minutes` after the previous clip ended, or when both it and the scene have a position and
    it is more than `distance_m` from the scene's (mean) position. A clip without a position
    follows time alone. Clips whose capture time cannot be read keep their place in the list and
    stay with the clip before them."""
    scenes: list[Scene] = []
    timed = [(s, _when(s)) for s in sources]
    known = sorted((x for x in timed if x[1] is not None), key=lambda x: (x[1], x[0].id))
    order: list[tuple[Source, datetime | None]] = []
    # Clips without a time go right after the clip they follow in the project's own order.
    follows: dict[str, list[Source]] = {}
    last_known = None
    for s, t in timed:
        if t is None:
            follows.setdefault(last_known.id if last_known else "", []).append(s)
        else:
            last_known = s
    order += [(s, None) for s in follows.get("", [])]
    for s, t in known:
        order.append((s, t))
        order += [(x, None) for x in follows.get(s.id, [])]

    points: list[list[float]] = []
    prev_end: datetime | None = None
    for src, t in order:
        pos = src.info.gps if src.info.gps else None
        why = ""
        if not scenes:
            why = "first clip"
        elif t is not None and prev_end is not None and (t - prev_end).total_seconds() > gap_minutes * 60:
            why = _gap_text((t - prev_end).total_seconds())
        elif pos and points:
            centre = [sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)]
            if metres(pos, centre) > distance_m:
                why = _distance_text(metres(pos, centre))
        if why:
            scenes.append(Scene(number=len(scenes) + 1, why=why))
            points = []
        sc = scenes[-1]
        sc.clips.append(src)
        if pos:
            points.append(pos)
            sc.position = [
                round(sum(p[0] for p in points) / len(points), 6),
                round(sum(p[1] for p in points) / len(points), 6),
            ]
        if t is not None:
            end = t + timedelta(seconds=src.info.duration)
            sc.start = t if sc.start is None else min(sc.start, t)
            sc.end = end if sc.end is None else max(sc.end, end)
            prev_end = end if prev_end is None else max(prev_end, end)
    return scenes


# ------------------------------------------------------------------------------- names


def _names_path(project: Project) -> Path:
    return project.root / NAMES_FILE


def load_names(project: Project) -> dict[str, str]:
    """{first clip id of a scene: its name}. Keyed by clip, so adding footage later does not move
    names onto other scenes."""
    try:
        data = json.loads(_names_path(project).read_text())
    except (OSError, ValueError):
        return {}
    names = data.get("names") if isinstance(data, dict) else None
    return (
        {str(k): str(v) for k, v in names.items() if isinstance(v, str) and v.strip()}
        if isinstance(names, dict)
        else {}
    )


def save_name(project: Project, scene: Scene, name: str) -> None:
    names = load_names(project)
    for src in scene.clips:  # one name per scene, even if its first clip changed
        names.pop(src.id, None)
    if name.strip():
        names[scene.clips[0].id] = name.strip()
    path = _names_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"names": names}, indent=1, ensure_ascii=False))
    tmp.replace(path)


def scenes_for(project: Project) -> list[Scene]:
    """The project's scenes, with the names given so far."""
    s = project.workspace.settings
    changed = False
    for src in project.sources:
        if src.info.gps is None:  # probed before positions were read
            src.info.gps = media.read_gps(Path(src.path)) if not src.missing else []
            changed = changed or not src.missing
    if changed:
        project.save()
    scenes = cluster(project.sources, s.scene_gap_minutes, s.scene_distance_m)
    names = load_names(project)
    for sc in scenes:
        sc.given_name = next((names[src.id] for src in sc.clips if src.id in names), "")
    return scenes


def scene_of(scenes: list[Scene]) -> dict[str, Scene]:
    return {src.id: sc for sc in scenes for src in sc.clips}


def _span(sc: Scene) -> str:
    if sc.start is None or sc.end is None:
        return "time unknown"
    a, b = sc.start.astimezone(timezone.utc), sc.end.astimezone(timezone.utc)
    same_day = a.date() == b.date()
    return f"{a:%Y-%m-%d %H:%M}–{b:%H:%M} UTC" if same_day else f"{a:%Y-%m-%d %H:%M} – {b:%Y-%m-%d %H:%M} UTC"


def lines(scenes: list[Scene]) -> list[str]:
    """The scene table for footage.md and `roughcut scenes`."""
    from .timebase import fmt_seconds

    if not scenes:
        return []
    out = ["| scene | name | when (camera clock) | clips | footage | starts because |", "|---|---|---|---|---|---|"]
    for sc in scenes:
        n = len(sc.clips)
        out.append(
            f"| {sc.number} | {sc.name} | {_span(sc)} | {sc.clip_range} ({n} clip{'s' if n != 1 else ''}) | "
            f"{fmt_seconds(sc.seconds)} | {sc.why} |"
        )
    return out
