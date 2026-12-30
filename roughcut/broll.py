"""B-roll candidates: every stretch of a shot nobody talks over, and the best window inside it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from . import media, quality
from .analyze import Analysis, SourceCache, load_analysis, load_quality
from .fonts import load_font
from .project import Project, Source
from .safety import own_file
from .shots import Shot
from .taste import settings_for
from .transcribe import Word


@dataclass
class Candidate:
    clip: str
    shot: Shot
    start: float  # the free stretch
    end: float
    best: quality.Score | None  # None: no picture measurements (file could not be decoded)

    @property
    def length(self) -> float:
        return self.end - self.start

    @property
    def pick(self) -> quality.Score:
        """`best`, where it is known to be there (only scored candidates are ranked)."""
        assert self.best is not None
        return self.best

    def line(self) -> str:
        if self.best is None:
            return f"b-roll {self.start:.1f}–{self.end:.1f}: not scored"
        return f"b-roll {self.start:.1f}–{self.end:.1f}: best {self.best.start:.1f}–{self.best.end:.1f} · {self.best.text()}"


def free_spans(a: float, b: float, words: list[Word], pad: float = 0.6) -> list[tuple[float, float]]:
    """The parts of [a, b] at least `pad` away from any word."""
    spans = []
    cur = a
    for w in sorted(words, key=lambda w: w.start):
        if w.start - pad > cur:
            spans.append((cur, w.start - pad))
        cur = max(cur, w.end + pad)
    if b > cur:
        spans.append((cur, b))
    return spans


def candidates(project: Project, src: Source, a: Analysis, q: quality.Quality | None = None) -> list[Candidate]:
    """Stretches the draft may use as b-roll, each with its best window. Inside a talking shot only a
    long silent stretch counts."""
    s = settings_for(project)
    if q is None:
        q = load_quality(project, src)
    out: list[Candidate] = []
    for shot in a.shots:
        talk = [w for w in a.words if w.end > shot.start and w.start < shot.end]
        min_len = s.broll_min if not talk else max(3.0, s.broll_min)
        for f0, f1 in free_spans(shot.start, shot.end, talk):
            if f1 - f0 < min_len:
                continue
            best = None
            if q.n:
                best = quality.best_window(
                    q, f0, f1, longest=s.broll_max, shortest=max(1.0, min(s.broll_min, s.broll_max))
                )
            out.append(Candidate(src.id, shot, f0, f1, best))
    return out


def all_candidates(project: Project) -> list[Candidate]:
    out: list[Candidate] = []
    for src in project.sources:
        if src.missing:
            continue
        try:
            a = load_analysis(project, src)
        except FileNotFoundError:
            continue
        out += candidates(project, src, a)
    return out


def usable(project: Project) -> tuple[list[Candidate], list[Candidate]]:
    """Every stretch nobody talks over, split into (bright enough to use, too dark)."""
    limit = project.workspace.settings.dark_luma
    every = all_candidates(project)
    return [c for c in every if c.shot.luma >= limit], [c for c in every if c.shot.luma < limit]


def too_dark(project: Project) -> int:
    """How many b-roll stretches are left out of the ranking for being too dark."""
    return len(usable(project)[1])


def picks_sheet(project: Project, count: int = 10) -> tuple[Path, list[Candidate], list[Candidate]]:
    """A sheet of the best and the worst `count` picks (three frames each: start, middle, end of the
    chosen window), for judging the scoring by eye."""
    s = project.workspace.settings
    scored = [c for c in all_candidates(project) if c.best is not None and c.shot.luma >= s.dark_luma]
    if not scored:
        raise ValueError(
            f"Project {project.name} has no b-roll candidates: every shot has speech over it, "
            "is very dark, or is shorter than broll_min."
        )
    scored.sort(key=lambda c: (-c.pick.total, c.clip, c.start))
    top = scored[:count]
    bottom = [c for c in scored[::-1][:count] if c not in top]
    tw, th = 300, 169
    font, small = load_font(None, 16), load_font(None, 13)
    rows = [("BEST", c) for c in top] + [("WORST", c) for c in bottom]

    def frames(c: Candidate):
        src = project.source(c.clip)
        video = SourceCache(project, src).proxy or Path(src.path)
        b = c.pick
        imgs = media.grab_frames(video, [b.start + 0.05, (b.start + b.end) / 2, b.end - 0.1], tw)
        for im in imgs:
            im.thumbnail((tw, th))
        return imgs

    with ThreadPoolExecutor(max_workers=4) as pool:
        thumbs = list(pool.map(lambda r: frames(r[1]), rows))
    row_h = th + 48
    sheet = Image.new("RGB", (3 * (tw + 6) + 6, len(rows) * (row_h + 8) + 8), (18, 18, 18))
    draw = ImageDraw.Draw(sheet)
    for k, ((kind, c), imgs) in enumerate(zip(rows, thumbs)):
        y = 8 + k * (row_h + 8)
        rank = k + 1 if kind == "BEST" else len(scored) - (k - len(top))
        colour = (120, 220, 120) if kind == "BEST" else (240, 130, 110)
        draw.text(
            (8, y),
            f"{kind} #{rank} of {len(scored)}   {c.clip} {c.pick.start:.1f}–{c.pick.end:.1f}s   "
            f"(free {c.start:.1f}–{c.end:.1f}s)",
            fill=colour,
            font=font,
        )
        draw.text((8, y + 23), c.pick.text(), fill=(215, 215, 215), font=small)
        for j, im in enumerate(imgs):
            x = 6 + j * (tw + 6)
            sheet.paste(im, (x + (tw - im.width) // 2, y + 44 + (th - im.height) // 2))
    path = project.analysis_dir / "broll_picks.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(own_file(path), quality=85)
    return path, top, bottom
