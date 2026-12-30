"""Projects: an ordered list of source clips with stable ids (C001, C002, ...).

Ids never change once assigned, so a plan written against them keeps working
when new footage is added later (new files get the next free id).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import cachefile, media
from .config import Workspace
from .media import MediaInfo


@dataclass
class Source:
    id: str
    path: str
    info: MediaInfo
    missing: bool = False
    changed: bool = False  # the file on disk is not the one that was probed (replaced or re-exported)
    shown: str = field(default="", compare=False)  # set by the project when two files share a name

    @property
    def filename(self) -> str:
        return Path(self.path).name

    @property
    def name(self) -> str:
        """What to call the file in lists and messages: its name, with as much of its folder as
        it takes to tell it from another file of the same name ("day2/clip.mp4")."""
        # Names go into lists that are read line by line: a line break in one must not look like a new line.
        return "".join(c if c.isprintable() else "?" for c in self.shown or self.filename)

    @property
    def key(self) -> str:
        return source_key(self.info)


def changed_on_disk(info: MediaInfo) -> bool:
    """True if the file at info.path is no longer the one that was probed (size or modified time
    differ). The cache key is made from those, so stale stored facts would keep pointing at the
    analysis of the old file."""
    try:
        st = Path(info.path).stat()
    except OSError:
        return False  # gone: that is `missing`, not `changed`
    return st.st_size != info.size or int(st.st_mtime) != int(info.mtime)


def source_key(info: MediaInfo) -> str:
    """Identity of a file's content for caching: path + size + mtime."""
    raw = f"{info.path}|{info.size}|{int(info.mtime)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


@dataclass
class Project:
    name: str
    root: Path
    workspace: Workspace
    footage: list[str] = field(default_factory=list)
    sources: list[Source] = field(default_factory=list)
    order: str = "capture"  # capture | name

    # --- paths ---
    @property
    def file(self) -> Path:
        return self.root / "project.json"

    @property
    def plan_file(self) -> Path:
        return self.root / "plan.json"

    @property
    def analysis_dir(self) -> Path:
        return self.root / "analysis"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"

    def source(self, sid: str) -> Source:
        for s in self.sources:
            if s.id == sid:
                return s
        known = ", ".join(s.id for s in self.sources[:12])
        raise KeyError(f"unknown clip id {sid!r} (known: {known}{'...' if len(self.sources) > 12 else ''})")

    def away(self) -> list[tuple[str, set[str]]]:
        """Footage that cannot be reached because a whole drive or folder is gone: what is away, in
        words, and the clips it holds. A single missing file in a folder that is there is not in
        here: those are named one by one."""
        groups: dict[tuple[str, Path], list[Source]] = {}
        for s in self.sources:
            why = media.away(Path(s.path)) if s.missing else None
            if why:
                groups.setdefault(why, []).append(s)
        out = []
        for (kind, where), clips in groups.items():
            n = f"{len(clips)} of this project's {len(self.sources)} clips"
            if kind == "drive":
                folders = sorted({str(Path(s.path).parent) for s in clips})
                under = folders[0] if len(folders) == 1 else f"{where}, in {len(folders)} folders"
                text = f"the drive “{where.name}” is not connected: {n} are on it ({under})"
            else:
                text = f"the footage folder {where} is not there: {n} are in it"
            out.append((text, {s.id for s in clips}))
        return out

    def away_error(self) -> str | None:
        """What to tell someone whose command needs footage that is away, or None if it is all here."""
        away = self.away()
        return with_fix(away[0][0]) if away else None

    def cache_dir(self, src: Source) -> Path:
        d = self.workspace.cache_dir / src.key
        d.mkdir(parents=True, exist_ok=True)
        return d

    def name_sources(self) -> None:
        """Give files that share a name a folder prefix, so every list and message says which."""
        groups: dict[str, list[Source]] = {}
        for s in self.sources:
            s.shown = ""
            groups.setdefault(s.filename.lower(), []).append(s)
        for same in groups.values():
            if len(same) < 2:
                continue
            parts = {s.id: Path(s.path).parts for s in same}
            for depth in range(2, max(len(p) for p in parts.values()) + 1):
                shown = {sid: "/".join(p[-depth:]) for sid, p in parts.items()}
                if len(set(shown.values())) == len(same):
                    break
            for s in same:
                s.shown = shown[s.id]

    # --- persistence ---
    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = {
            "name": self.name,
            "footage": self.footage,
            "order": self.order,
            "sources": [{"id": s.id, "path": s.path, "info": s.info.to_dict()} for s in self.sources],
        }
        cachefile.write_text(self.file, json.dumps(data, indent=1))

    @classmethod
    def load(cls, ws: Workspace, name: str) -> Project:
        root = ws.project_dir(name)
        f = root / "project.json"
        if not f.is_file():
            existing = (
                sorted(p.name for p in ws.projects_dir.iterdir() if (p / "project.json").is_file())
                if ws.projects_dir.is_dir()
                else []
            )
            raise FileNotFoundError(
                f"No project {name!r} in {ws.projects_dir}. Existing: {', '.join(existing) or 'none'}. "
                f"Create one with `roughcut new {name} <footage folder>`."
            )
        return cls.read(ws, f)

    @classmethod
    def read(cls, ws: Workspace, f: Path) -> Project:
        """The project described by this project.json."""
        root = f.parent
        fix = f"Move it away and run `roughcut new {root.name} <footage folder>` to make it again; analysis is kept."
        data = cachefile.load_object(f, fix)
        try:
            return cls._from_data(ws, root, data)
        except (TypeError, AttributeError, KeyError, ZeroDivisionError) as e:
            raise ValueError(f"{f} is not what RoughCut writes there ({type(e).__name__}: {e}). {fix}") from e

    @classmethod
    def _from_data(cls, ws: Workspace, root: Path, data: dict) -> Project:
        # The folder is the name. The stored one only says how it was capitalised.
        stored = data.get("name")
        name = stored if isinstance(stored, str) and stored.lower() == root.name.lower() else root.name
        for s in data["sources"]:
            if not re.fullmatch(r"C\d+", str(s["id"])):  # it becomes part of file names
                raise ValueError(f"{root.name}/project.json: {s['id']!r} is not a clip id (C001, C002, …)")
        proj = cls(
            name=name,
            root=root,
            workspace=ws,
            footage=data.get("footage", []),
            order=data.get("order", "capture"),
        )
        for s in data["sources"]:
            src = Source(id=s["id"], path=s["path"], info=MediaInfo.from_dict(s["info"]))
            src.missing = not Path(src.path).exists()
            src.changed = changed_on_disk(src.info)
            proj.sources.append(src)
        proj.name_sources()
        return proj


def with_fix(text: str) -> str:
    """One of `Project.away`'s sentences, with what to do about it."""
    fix = (
        "Connect it and run this again"
        if text.startswith("the drive")
        else "If it was moved or renamed, put it back where it was and run this again"
    )
    return f"{text}. {fix}"


def sort_key(info: MediaInfo, order: str) -> tuple:
    if order == "name":
        return (Path(info.path).parent.as_posix(), Path(info.path).name.lower())
    # Capture time first; ties (burst recordings) broken by name, which cameras increment.
    return (info.creation_time or "", Path(info.path).name.lower())


def next_id(existing: list[Source]) -> str:
    n = max((int(s.id[1:]) for s in existing if s.id[1:].isdigit()), default=0) + 1
    return f"C{n:03d}"
