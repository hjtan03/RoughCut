"""What the workspace cache holds and how big it is (`roughcut clean --cache`)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import micsync
from .config import Workspace
from .project import Project

RENDER_DIRS = {"preview_segments": "preview pieces", "reel_segments": "left-out reel pieces"}
KINDS = (("proxy", "proxies"), ("audio16k", "analysis audio"), ("audio.npz", "audio analysis"),
         ("picture", "picture analysis"), ("quality", "picture quality"), ("transcript", "transcripts"),
         ("analysis", "clip summaries"), ("shots", "clip summaries"))


@dataclass
class CacheReport:
    root: Path
    total: int = 0
    kinds: dict[str, tuple[int, int]] = field(default_factory=dict)        # label -> (bytes, files)
    projects: dict[str, tuple[int, int]] = field(default_factory=dict)     # project -> (bytes, clips with a cache)
    shared: int = 0                 # bytes counted under more than one project
    unused: tuple[int, int] = (0, 0)                                       # (bytes, folders) no project uses
    renders: int = 0                # bytes `roughcut clean` frees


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
            try:                          # a separate mic's audio belongs to the project whose footage holds it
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
    out.append(f"`roughcut clean` frees {size(rep.renders)} (preview and reel pieces; rebuilt on the next build)."
               if rep.renders else "`roughcut clean` has nothing to free (no preview or reel pieces).")
    if rep.unused[1]:
        out.append(f"`roughcut clean --all` also frees {size(rep.unused[0])}: analysis of {rep.unused[1]} "
                   f"file{'s' if rep.unused[1] != 1 else ''} no project uses.")
    return out
