"""What the workspace cache holds and how big it is (`roughcut clean --cache`), and how much an
ingest is about to add to it."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import cachefile, media, micsync
from .config import Workspace
from .project import Project

RENDER_DIRS = {"preview_segments": "preview pieces", "reel_segments": "left-out reel pieces"}
KINDS = (
    ("proxy", "proxies"),
    ("audio16k", "analysis audio"),
    ("audio.npz", "audio analysis"),
    ("picture", "picture analysis"),
    ("quality", "picture quality"),
    ("transcript", "transcripts"),
    ("analysis", "clip summaries"),
    ("shots", "clip summaries"),
)


@dataclass
class CacheReport:
    root: Path
    total: int = 0
    kinds: dict[str, tuple[int, int]] = field(default_factory=dict)  # label -> (bytes, files)
    projects: dict[str, tuple[int, int]] = field(default_factory=dict)  # project -> (bytes, clips with a cache)
    shared: int = 0  # bytes counted under more than one project
    unused: tuple[int, int] = (0, 0)  # (bytes, folders) no project uses
    renders: int = 0  # bytes `roughcut clean` frees


def _kind(name: str) -> str:
    for prefix, label in KINDS:
        if name.startswith(prefix):
            return label
    return "other"


def _tree(path: Path) -> list[tuple[str, int]]:
    out = []
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            try:
                out.append((name, os.lstat(os.path.join(dirpath, name)).st_size))
            except OSError:
                pass
    return out


def report(ws: Workspace) -> CacheReport:
    rep = CacheReport(root=ws.cache_dir)
    if not ws.cache_dir.is_dir():
        return rep
    sizes: dict[str, int] = {}

    def add(label: str, size: int) -> None:
        b, n = rep.kinds.get(label, (0, 0))
        rep.kinds[label] = (b + size, n + 1)

    for d in sorted(ws.cache_dir.iterdir()):
        if not d.is_dir():
            continue
        files = _tree(d)
        size = sum(s for _, s in files)
        rep.total += size
        if d.name in RENDER_DIRS:
            rep.renders += size
            for _name, s in files:
                add(RENDER_DIRS[d.name], s)
            continue
        sizes[d.name] = size
        for name, s in files:
            add(_kind(name), s)
    used: dict[str, int] = {}
    if ws.projects_dir.is_dir():
        for d in sorted(ws.projects_dir.iterdir()):
            if not (d / "project.json").is_file():
                continue
            try:
                keys = {s.key for s in Project.load(ws, d.name).sources}
            except (OSError, ValueError, KeyError, TypeError):
                continue
            mine = [k for k in keys if k in sizes]
            rep.projects[d.name] = (sum(sizes[k] for k in mine), len(mine))
            for k in mine:
                used[k] = used.get(k, 0) + 1
            try:  # a separate mic's audio belongs to the project whose footage holds it
                for k in micsync.cache_names(Project.load(ws, d.name)):
                    used.setdefault(k, 1)
            except (OSError, ValueError, KeyError, TypeError):
                pass
    rep.shared = sum(sizes[k] * (n - 1) for k, n in used.items() if n > 1)
    orphans = [k for k in sizes if k not in used]
    rep.unused = (sum(sizes[k] for k in orphans), len(orphans))
    return rep


def size(n: int) -> str:
    for unit, div in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if n >= div:
            return f"{n / div:.1f} {unit}" if n / div < 100 else f"{n / div:.0f} {unit}"
    return f"{n} B"


def lines(rep: CacheReport) -> list[str]:
    if not rep.total:
        return [f"cache: empty ({rep.root})"]
    out = [f"cache: {size(rep.total)} in {rep.root}", ""]
    for label, (b, n) in sorted(rep.kinds.items(), key=lambda kv: -kv[1][0]):
        out.append(f"  {label:<22}{size(b):>10}  {n} file{'s' if n != 1 else ''}")
    if rep.projects:
        out += ["", "by project:"]
        for name, (b, n) in sorted(rep.projects.items(), key=lambda kv: -kv[1][0]):
            out.append(f"  {name:<22}{size(b):>10}  {n} clip{'s' if n != 1 else ''}")
        if rep.shared:
            out.append(f"  ({size(rep.shared)} of that is shared between projects and counted more than once)")
    out.append("")
    out.append(
        f"`roughcut clean` frees {size(rep.renders)} (preview and reel pieces; rebuilt on the next build)."
        if rep.renders
        else "`roughcut clean` has nothing to free (no preview or reel pieces)."
    )
    if rep.unused[1]:
        out.append(
            f"`roughcut clean --all` also frees {size(rep.unused[0])}: analysis of {rep.unused[1]} "
            f"file{'s' if rep.unused[1] != 1 else ''} no project uses."
        )
    return out


# --- what an ingest is about to write ---------------------------------------------------------

BIG = 1_000_000_000  # an ingest that writes this much or more says so first and is checked against the free space
SOUND_RATE = 32_000  # bytes a second of audio16k.wav: 16 kHz, one channel, 16 bits
# Bytes a second of a 540p proxy, for a workspace with none to go by. A handheld 4K 59.94 fps clip
# came to 190 000; a busier picture takes more, and for a warning about a full disk a figure that is
# too high costs less than one that is too low.
PROXY_RATE_540 = 300_000
LEARN_FROM = 600.0  # seconds of footage with a proxy in the cache before the workspace's own figure is used


@dataclass
class IngestSize:
    clips: int = 0  # proxies to make
    proxies: int = 0  # bytes they will add
    sound: int = 0  # bytes of analysis sound to add
    measured: bool = False  # the proxy figure comes from this workspace's own proxies

    @property
    def total(self) -> int:
        return self.proxies + self.sound


def proxy_rate(ws: Workspace, height: int) -> tuple[float, bool]:
    """(bytes a second of footage for a proxy of this height, was that measured here?). The proxies
    are encoded to a quality, not to a size, so the footage decides: what this workspace's own
    proxies came to is the best guide, once there is enough of them."""
    from .analyze import proxy_height_at

    size_sum, seconds = 0, 0.0
    for d in ws.cache_dir.iterdir() if ws.cache_dir.is_dir() else []:
        proxy = d / media.PROXY
        if not proxy.is_file() or proxy_height_at(d) != height:
            continue
        facts = cachefile.read_json(d / "analysis.json")
        dur = facts.get("duration") if isinstance(facts, dict) else None
        if isinstance(dur, (int, float)) and dur > 0:
            size_sum += proxy.stat().st_size
            seconds += float(dur)
    if seconds >= LEARN_FROM:
        return size_sum / seconds, True
    return PROXY_RATE_540 * (height / 540) ** 2, False


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def ingest_size(proj: Project, force: bool = False, proxy: bool = True) -> IngestSize:
    """How much `roughcut ingest` will add to the cache for this project. Reads only: no folder is
    made. A file that is made again replaces the old one, so only the difference counts."""
    from .analyze import proxy_wanted

    ws = proj.workspace
    height = int(ws.settings.proxy_height)
    rate, measured = proxy_rate(ws, height)
    out = IngestSize(measured=measured)
    for src in proj.sources:
        if src.missing or src.changed:
            continue
        d = ws.cache_dir / src.key
        dur = max(0.0, float(src.info.duration))
        if proxy and src.info.has_video and proxy_wanted(d, height, force):
            out.clips += 1
            out.proxies += max(0, round(rate * dur) - _size_of(d / media.PROXY))
        if src.info.has_audio and (force or not (d / "audio16k.wav").is_file()):
            out.sound += max(0, round(SOUND_RATE * dur) - _size_of(d / "audio16k.wav"))
    return out


def free_bytes(path: Path) -> int:
    """Free space on the disk that holds `path` (which need not exist yet)."""
    p = path.resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def ingest_notice(est: IngestSize, free: int, height: int) -> str:
    """One line before a big ingest: what it writes and what that leaves."""
    parts = []
    if est.proxies:
        parts.append(
            f"{height}p working copies of {est.clips} clip{'s' if est.clips != 1 else ''} ({size(est.proxies)})"
        )
    if est.sound:
        parts.append(f"sound for analysis ({size(est.sound)})")
    basis = ""
    if est.proxies:
        basis = (
            " The figure for the working copies comes from the ones already in this workspace."
            if est.measured
            else " The figure for the working copies is a first guess, on the high side: this workspace has too few to go by."
        )
    return (
        f"this ingest writes about {size(est.total)} to the workspace's disk: {' and '.join(parts)}. "
        f"Free now: {size(free)}; after: about {size(max(0, free - est.total))}.{basis}"
    )


def ingest_stop(est: IngestSize, free: int, floor_gb: float, proxy: bool) -> str | None:
    """Why this ingest should not start as it is, with what to do, or None if there is room."""
    after = free - est.total
    if after >= floor_gb * 1e9:
        return None
    why = (
        f"There is not room for it: about {size(est.total)} to write, {size(free)} free."
        if after < 0
        else f"That would leave about {size(after)} free, less than the {floor_gb:g} GB kept free "
        "(`min_free_gb` in roughcut.toml)."
    )
    ways = ["free some space (`roughcut clean --cache` shows what the cache holds) and run this again"]
    if proxy and est.proxies:
        ways.append(
            f"add --no-proxy to make no working copies ({size(est.proxies)} less; contact sheets and previews are slower)"
        )
    if after >= 0:
        ways.append("add --low-disk to go ahead anyway")
    return f"{why} Nothing was started. To go on: " + "; or ".join(ways) + "."
