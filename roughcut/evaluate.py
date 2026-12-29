"""Score tightening against labels the editor made by ear.

The editor puts clips on a Resolve timeline, drops a marker on every "um", every stretch of dead air,
every place a cut belongs and every place one must not land, and exports the timeline as FCPXML.
`roughcut eval` tightens each labelled clip whole (start to end, independent of any plan.json) and
compares what was removed with the labels. Results are kept per labels file; a later run that does
worse than the stored baseline fails.

Marker names (case does not matter; anything after the first word is a free note):

    um | uh | filler        a filler. A point inside it, or a marker with a duration covering it.
    dead | pause            dead air that should go. A point inside it, or a duration.
    cut                     a cut belongs on this frame (within 3 frames).
    keep | no cut           nothing here may be removed, and no cut may land within 3 frames.

Source times come from differences inside the labels file alone (marker time minus the start the
file itself gives the clip), never from what RoughCut believes a file's timecode is.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import __version__
from .build import Builder, BuildError, Timeline
from .plan import Plan
from .project import Project, Source
from .taste import settings_for

TOLERANCE_FRAMES = 3
KINDS = ("filler", "dead", "cut", "keep")
_NAMES = {
    "filler": ("um", "umm", "ummm", "uh", "uhh", "uhm", "er", "erm", "hmm", "filler"),
    "dead": ("dead", "dead air", "pause", "silence", "air"),
    "cut": ("cut", "cut here"),
    "keep": ("keep", "no cut", "nocut", "don't cut", "dont cut", "do not cut"),
}
_CLIP_TAGS = {"asset-clip", "clip", "video", "audio", "gap", "ref-clip", "sync-clip", "mc-clip", "title"}
_MARKER_TAGS = {"marker", "chapter-marker"}


class LabelsError(ValueError):
    pass


@dataclass
class Label:
    clip: str  # source id
    kind: str  # filler | dead | cut | keep
    start: float  # seconds from the start of the file
    end: float  # == start for a point
    text: str = ""

    @property
    def key(self) -> str:
        return f"{self.clip} {self.kind} {self.start:.3f}"

    @property
    def mid(self) -> float:
        return (self.start + self.end) / 2


@dataclass
class Labels:
    labels: list[Label] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)  # markers whose name is not a label
    unmatched: list[str] = field(default_factory=list)  # media in the file that is not in the project
    sha: str = ""


# ------------------------------------------------------------------------------------- reading


def _t(text: str | None) -> Fraction:
    if not text:
        return Fraction(0)
    text = text.strip()
    if text.endswith("s"):
        text = text[:-1]
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise LabelsError(f"not a time: {text!r}") from None


def kind_of(*texts: str | None) -> str | None:
    """The label a marker's name (or, failing that, its note) stands for."""
    for text in texts:
        t = re.sub(r"\s+", " ", (text or "").strip().lower().replace("’", "'"))
        if not t:
            continue
        for kind in ("keep", "dead", "cut", "filler"):  # "no cut" before "cut"
            for name in sorted(_NAMES[kind], key=len, reverse=True):
                if t == name or re.match(re.escape(name) + r"(?![a-z])", t):
                    return kind
    return None


def _asset_file(asset: ET.Element) -> str:
    src = asset.get("src") or ""
    if not src:
        rep = asset.find("media-rep")
        src = (rep.get("src") if rep is not None else None) or ""
    if not src:
        return ""
    u = urlparse(src)
    return unquote(u.path) if u.scheme in ("file", "") else ""


def _match(project: Project, path: str, name: str) -> Source | None:
    """The project source an asset in the labels file is: by file, else by a file name only one has."""
    if path:
        try:
            real = Path(path).resolve()
            for s in project.sources:
                if Path(s.path).resolve() == real or (
                    real.exists() and Path(s.path).exists() and real.samefile(s.path)
                ):
                    return s
        except OSError:
            pass
    for want in (Path(path).name if path else "", name):
        if not want:
            continue
        same = [
            s
            for s in project.sources
            if Path(s.path).name.lower() == want.lower() or Path(s.path).stem.lower() == want.lower()
        ]
        if len(same) == 1:
            return same[0]
    return None


def read_labels(path: Path, project: Project) -> Labels:
    try:
        data = Path(path).read_bytes()
    except OSError as e:
        raise LabelsError(f"{path}: cannot be read ({e.strerror or e})") from e
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise LabelsError(f"{Path(path).name} is not an FCPXML file ({e})") from e
    if root.tag != "fcpxml":
        raise LabelsError(
            f"{Path(path).name} is not an FCPXML file (it starts with <{root.tag}>). "
            "In Resolve: File > Export > Timeline, format FCPXML."
        )
    out = Labels(sha=hashlib.sha1(data).hexdigest()[:16])
    assets = {a.get("id", ""): a for a in root.iter("asset")}
    sources: dict[str, Source | None] = {}

    def source_for(ref: str | None) -> Source | None:
        if ref is None or ref not in assets:
            return None
        if ref not in sources:
            a = assets[ref]
            sources[ref] = _match(project, _asset_file(a), a.get("name") or "")
            if sources[ref] is None:
                out.unmatched.append(a.get("name") or _asset_file(a) or ref)
        return sources[ref]

    # First pass: where each piece of media sits on the timeline, and every marker's own position.
    spans: list[tuple[Fraction, Fraction, int, str, Fraction]] = []  # start, end, lane, asset, asset time at start
    marks: list[
        tuple[ET.Element, Fraction, str | None, Fraction | None]
    ] = []  # marker, timeline time, asset, asset time

    def media_of(el: ET.Element) -> tuple[str, Fraction, Fraction] | None:
        """(asset id, child offset, child start) for the media an element plays."""
        if (ref := el.get("ref", "")) in assets:
            return ref, _t(el.get("start")), _t(el.get("start"))
        if el.tag == "clip":
            for child in el:
                if child.tag in ("video", "audio", "asset-clip") and (ref := child.get("ref", "")) in assets:
                    return ref, _t(child.get("offset")), _t(child.get("start"))
        return None

    def walk(el: ET.Element, to_timeline) -> None:
        """`to_timeline` turns a time in the parent's own timebase into timeline time."""
        for child in el:
            if child.tag == "spine":
                walk(child, to_timeline)
                continue
            if child.tag not in _CLIP_TAGS:
                continue
            offset, start, dur = _t(child.get("offset")), _t(child.get("start")), _t(child.get("duration"))
            base = to_timeline(offset)

            def local(t: Fraction, base=base, start=start) -> Fraction:
                return base + (t - start)

            media = media_of(child)
            if media and child.tag != "audio":
                ref, m_off, m_start = media
                asset_at_start = start - m_off + m_start if child.tag == "clip" else start
                spans.append((base, base + dur, int(child.get("lane") or 0), ref, asset_at_start))
            for mk in child:
                if mk.tag in _MARKER_TAGS:
                    t = _t(mk.get("start"))
                    if media:
                        ref, m_off, m_start = media
                        marks.append((mk, local(t), ref, t - m_off + m_start if child.tag == "clip" else t))
                    else:
                        marks.append((mk, local(t), None, None))
            walk(child, local)

    for seq in root.iter("sequence"):
        tc0 = _t(seq.get("tcStart"))
        walk(seq, lambda t, tc0=tc0: t - tc0)
        for mk in seq:  # markers on the timeline itself
            if mk.tag in _MARKER_TAGS:
                marks.append((mk, _t(mk.get("start")) - tc0, None, None))

    seen: set[str] = set()
    for mk, at, ref, asset_time in marks:
        name, note = mk.get("value"), mk.get("note")
        kind = kind_of(name, note)
        if kind is None:
            out.ignored.append((name or note or "(unnamed)").strip())
            continue
        if ref is None or asset_time is None:
            # A marker on a gap or on the timeline: it labels the media under it (lowest lane first).
            under = sorted((s for s in spans if s[0] <= at < s[1]), key=lambda s: (abs(s[2]), s[0]))
            if not under:
                out.ignored.append(f"{name or kind} (no clip under it)")
                continue
            ref, asset_time = under[0][3], under[0][4] + (at - under[0][0])
        src = source_for(ref)
        if src is None:
            continue
        start = float(asset_time - _t(assets[ref].get("start")))
        dur = float(_t(mk.get("duration")))
        frame = 1 / float(src.info.fps)
        end = start + dur if dur > 1.5 * frame else start  # a one-frame marker is a point
        lab = Label(src.id, kind, round(start, 4), round(end, 4), (name or note or "").strip())
        if lab.key not in seen:  # the same clip used twice on the timeline
            seen.add(lab.key)
            out.labels.append(lab)
    out.labels.sort(key=lambda lab: (lab.clip, lab.start, lab.kind))
    out.unmatched = sorted(set(out.unmatched))
    return out


# ------------------------------------------------------------------------------------- scoring


@dataclass
class Removal:
    clip: str
    start: float
    end: float
    reason: str
    kind: str  # filler | dead
    verdict: str = ""  # right | unlabelled | bad
    label: str = ""

    @property
    def key(self) -> str:
        return f"{self.clip} {self.kind} {self.start:.2f}-{self.end:.2f}"


@dataclass
class Result:
    labels: list[tuple[Label, bool, str]] = field(default_factory=list)  # label, good outcome, detail
    removals: list[Removal] = field(default_factory=list)
    edges: list[tuple[str, float, bool]] = field(default_factory=list)  # clip, time, on a "cut" label
    metrics: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def tighten_whole(project: Project, clips: list[str]) -> Timeline:
    """Every labelled clip, start to end, tightened: what the labels are scored against."""
    plan = Plan.from_dict(
        {
            "title": "eval",
            "items": [
                {"clip": cid, "in": 0, "out": project.source(cid).info.duration, "tighten": True, "punch": "none"}
                for cid in clips
            ],
        }
    )
    tl = Builder(project, plan).build()
    if tl.errors:
        raise BuildError(tl.errors)
    return tl


def _ratio(hit: int, total: int) -> float | None:
    return round(hit / total, 4) if total else None


def score(project: Project, labels: Labels, tl: Timeline) -> Result:
    res = Result()
    by_clip: dict[str, list[Label]] = {}
    for lab in labels.labels:
        by_clip.setdefault(lab.clip, []).append(lab)
    for cid, labs in by_clip.items():
        src = project.source(cid)
        tol = TOLERANCE_FRAMES / float(src.info.fps) + 1e-6
        removed = [
            Removal(r.clip, r.start, r.end, r.reason, "filler" if r.reason.startswith("filler") else "dead")
            for r in tl.removed
            if r.clip == cid
        ]
        pieces = [p for p in tl.pieces if p.clip == cid]
        edges = sorted(
            {round(t, 4) for p in pieces for t in (p.src_in, p.src_out) if 0.02 < t < src.info.duration - 0.02}
        )

        def covering(lab: Label) -> Removal | None:
            for r in removed:
                if lab.end > lab.start:
                    share = (min(lab.end, r.end) - max(lab.start, r.start)) / (lab.end - lab.start)
                    if share >= 0.5:
                        return r
                elif r.start - tol <= lab.start <= r.end + tol:
                    return r
            return None

        for lab in labs:
            if lab.kind in ("filler", "dead"):
                r = covering(lab)
                res.labels.append(
                    (lab, r is not None, f"removed {r.start:.2f}–{r.end:.2f}s ({r.reason})" if r else "left in")
                )
            elif lab.kind == "cut":
                near = min(edges, key=lambda t: abs(t - lab.start), default=None)
                ok = near is not None and abs(near - lab.start) <= tol
                frames = None if near is None else round(abs(near - lab.start) * float(src.info.fps))
                res.labels.append(
                    (
                        lab,
                        ok,
                        "cut on it"
                        if ok
                        else (
                            "no cut in this clip"
                            if near is None
                            else f"nearest cut {frames} frames away, at {near:.2f}s"
                        ),
                    )
                )
            else:  # keep
                bad = next((r for r in removed if r.start < lab.end + tol and r.end > lab.start - tol), None)
                res.labels.append(
                    (
                        lab,
                        bad is None,
                        "untouched"
                        if bad is None
                        else f"BAD CUT: {bad.start:.2f}–{bad.end:.2f}s removed ({bad.reason})",
                    )
                )
        for r in removed:
            keep = next(
                (lab for lab in labs if lab.kind == "keep" and r.start < lab.end + tol and r.end > lab.start - tol),
                None,
            )
            inside = [lab for lab in labs if lab.kind in ("filler", "dead") and r.start - tol <= lab.mid <= r.end + tol]
            want = [lab for lab in inside if lab.kind == r.kind] or (inside if r.kind == "dead" else [])
            at_cut = [
                lab
                for lab in labs
                if lab.kind == "cut" and min(abs(lab.start - r.start), abs(lab.start - r.end)) <= tol
            ]
            if keep is not None:
                r.verdict, r.label = "bad", keep.text or "keep"
            elif want or (r.kind == "dead" and at_cut):
                r.verdict, r.label = "right", (want or at_cut)[0].text
            else:
                r.verdict = "unlabelled"
            res.removals.append(r)
        cut_labels = [lab for lab in labs if lab.kind == "cut"]
        for t in edges:
            res.edges.append((cid, t, any(abs(lab.start - t) <= tol for lab in cut_labels)))

    def labelled(kind: str) -> tuple[int, int]:
        rows = [ok for lab, ok, _ in res.labels if lab.kind == kind]
        return sum(rows), len(rows)

    m: dict = {}
    for kind, name in (("filler", "fillers"), ("dead", "dead_air")):
        hit, total = labelled(kind)
        mine = [r for r in res.removals if r.kind == kind]
        right = sum(r.verdict == "right" for r in mine)
        m[name] = {
            "labelled": total,
            "removed": hit,
            "recall": _ratio(hit, total),
            "removals": len(mine),
            "right": right,
            "precision": _ratio(right, len(mine)),
        }
    hit, total = labelled("cut")
    clips_with_cut_labels = {lab.clip for lab in labels.labels if lab.kind == "cut"}
    made = [e for e in res.edges if e[0] in clips_with_cut_labels]
    m["cuts"] = {
        "labelled": total,
        "found": hit,
        "recall": _ratio(hit, total),
        "made": len(made),
        "right": sum(e[2] for e in made),
        "precision": _ratio(sum(e[2] for e in made), len(made)) if total else None,
    }
    kept, total = labelled("keep")
    m["bad_cuts"] = {"labelled": total, "bad": total - kept}
    res.metrics = m
    return res


# ------------------------------------------------------------------------------------- storing


def store_dir(project: Project, labels_path: Path) -> Path:
    p = Path(labels_path)
    name = p.parent.stem if p.name == "Info.fcpxml" else p.stem  # an exported folder: they all hold an Info
    return project.root / "eval" / re.sub(r"[^A-Za-z0-9._-]+", "-", name)


def _commit() -> str:
    try:
        root = Path(__file__).resolve().parent
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def snapshot(project: Project, labels: Labels, res: Result) -> dict:
    s = settings_for(project)  # what the tightening was really run with, taste rules included
    return {
        "when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "roughcut": __version__,
        "commit": _commit(),
        "labels_sha": labels.sha,
        "settings": {
            k: getattr(s, k)
            for k in ("whisper_model", "min_pause", "pause_keep", "filler_min_confidence", "audio_fillers", "fillers")
        },
        "metrics": res.metrics,
        "labels": {lab.key: ok for lab, ok, _ in res.labels},
        "wrong_removals": sorted(r.key for r in res.removals if r.verdict != "right"),
    }


def compare(base: dict, now: dict) -> tuple[list[str], list[str]]:
    """(what got worse, what got better) against the stored baseline."""
    worse: list[str] = []
    better: list[str] = []
    words = {
        "filler": ("filler no longer removed", "filler now removed"),
        "dead": ("dead air no longer removed", "dead air now removed"),
        "cut": ("cut no longer lands here", "cut now lands here"),
        "keep": ("BAD CUT, was untouched", "no longer cut"),
    }
    for key, was in base.get("labels", {}).items():
        ok = now["labels"].get(key)
        if ok is None or ok == was:
            continue
        clip, kind, at = key.split(" ")
        (better if ok else worse).append(f"{clip} {float(at):.2f}s: {words[kind][1 if ok else 0]}")

    def span(key: str) -> tuple[str, str, float, float]:
        clip, kind, times = key.split(" ")
        a, b = times.split("-")
        return clip, kind, float(a), float(b)

    old = [span(k) for k in base.get("wrong_removals", [])]
    new = [span(k) for k in now["wrong_removals"]]

    def known(one, many) -> bool:
        return any(o[0] == one[0] and o[2] < one[3] and o[3] > one[2] for o in many)

    for one in new:
        if not known(one, old):
            worse.append(f"{one[0]} {one[2]:.2f}–{one[3]:.2f}s: new removal no label asks for ({one[1]})")
    for one in old:
        if not known(one, new):
            better.append(f"{one[0]} {one[2]:.2f}–{one[3]:.2f}s: unasked-for removal is gone")
    return worse, better


def run(project: Project, labels_path: Path, accept: bool = False) -> dict:
    """Score, write the report, compare with the baseline. Returns what the command prints."""
    if labels_path.is_dir():  # Resolve and Final Cut export a folder, name.fcpxmld/Info.fcpxml
        inside = labels_path / "Info.fcpxml"
        if not inside.is_file():
            raise LabelsError(f"{labels_path.name} is a folder without an Info.fcpxml in it: pick the exported file.")
        labels_path = inside
    labels = read_labels(labels_path, project)
    if not labels.labels:
        why = ""
        if labels.unmatched:
            why = f" Its media ({', '.join(labels.unmatched[:3])}) is not in project {project.name}."
        elif labels.ignored:
            why = (
                f" It has {len(labels.ignored)} markers, none named um, dead, cut or keep "
                f"(first: {labels.ignored[0]!r})."
            )
        else:
            why = (
                " There are no markers in it at all: Resolve is reported to leave them out of its FCPXML export. "
                "Final Cut Pro writes them; or tell Claude the clip and time of each one."
            )
        raise LabelsError(f"{Path(labels_path).name} has no labels.{why}")
    clips = sorted({lab.clip for lab in labels.labels})
    tl = tighten_whole(project, clips)
    res = score(project, labels, tl)
    now = snapshot(project, labels, res)

    out = store_dir(project, labels_path)
    out.mkdir(parents=True, exist_ok=True)
    base_file = out / "baseline.json"
    base = None
    if base_file.is_file():
        try:
            base = json.loads(base_file.read_text())
        except (OSError, json.JSONDecodeError):
            base = None
    status = "first"
    worse: list[str] = []
    better: list[str] = []
    if base is not None:
        if base.get("labels_sha") != labels.sha:
            status = "labels-changed"
        else:
            worse, better = compare(base, now)
            status = "regression" if worse else ("better" if better else "same")
    if base is None or accept:
        base_file.write_text(json.dumps(now, indent=1))
    with open(out / "history.jsonl", "a") as f:
        f.write(
            json.dumps(
                {
                    **{k: now[k] for k in ("when", "roughcut", "commit", "labels_sha", "settings", "metrics")},
                    "status": status,
                    "accepted": bool(base is None or accept),
                }
            )
            + "\n"
        )
    (out / "report.md").write_text("\n".join(report_lines(project, labels, res, base, status, worse, better)) + "\n")
    return {
        "labels": labels,
        "result": res,
        "status": status,
        "worse": worse,
        "better": better,
        "baseline": base,
        "dir": out,
        "accepted": bool(base is None or accept),
    }


# ------------------------------------------------------------------------------------- printing


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def summary_lines(res: Result, base: dict | None = None) -> list[str]:
    m = res.metrics
    bm = (base or {}).get("metrics", {})

    def was(group: str, key: str) -> str:
        old = bm.get(group, {}).get(key)
        new = m[group].get(key)
        if base is None or old == new:
            return ""
        return f"  (was {_pct(old) if key in ('precision', 'recall') else old})"

    f, d, c, k = m["fillers"], m["dead_air"], m["cuts"], m["bad_cuts"]
    lines = [
        f"fillers   recall {_pct(f['recall'])} ({f['removed']} of {f['labelled']} labelled removed){was('fillers', 'recall')}",
        f"          precision {_pct(f['precision'])} ({f['right']} of {f['removals']} filler cuts are on a label){was('fillers', 'precision')}",
        f"dead air  recall {_pct(d['recall'])} ({d['removed']} of {d['labelled']} labelled removed){was('dead_air', 'recall')}",
        f"          precision {_pct(d['precision'])} ({d['right']} of {d['removals']} pause cuts are on a label){was('dead_air', 'precision')}",
    ]
    if c["labelled"]:
        lines += [
            f"cuts      recall {_pct(c['recall'])} ({c['found']} of {c['labelled']} labelled cuts have a cut within "
            f"{TOLERANCE_FRAMES} frames){was('cuts', 'recall')}",
            f"          precision {_pct(c['precision'])} ({c['right']} of {c['made']} cuts are on a label){was('cuts', 'precision')}",
        ]
    lines.append(f"bad cuts  {k['bad']} of {k['labelled']} keep labels were cut into{was('bad_cuts', 'bad')}")
    return lines


def report_lines(
    project: Project, labels: Labels, res: Result, base: dict | None, status: str, worse: list[str], better: list[str]
) -> list[str]:
    L = [
        f"# Eval: {project.name}",
        "",
        f"{len(labels.labels)} labels on {len({lab.clip for lab in labels.labels})} clips. Each clip is tightened "
        f"whole, start to end. A cut counts as on a label within {TOLERANCE_FRAMES} frames.",
        "",
        "```",
        *summary_lines(res, base if status not in ("first", "labels-changed") else None),
        "```",
        "",
    ]
    if status == "regression":
        L += ["## WORSE than the baseline", "", *[f"- {w}" for w in worse], ""]
    if better:
        L += ["## Better than the baseline", "", *[f"- {b}" for b in better], ""]
    if status == "labels-changed":
        L += ["The labels file has changed since the baseline was stored, so this run was not compared.", ""]
    L += ["## Labels", "", "| clip | source time | label | result |", "|---|---|---|---|"]
    for lab, ok, detail in res.labels:
        when = f"{lab.start:.2f}s" if lab.end == lab.start else f"{lab.start:.2f}–{lab.end:.2f}s"
        L.append(
            f"| {lab.clip} | {when} | {lab.kind}{'' if not lab.text or lab.text.lower() == lab.kind else f' ({lab.text})'} "
            f"| {'✓' if ok else '✗'} {detail} |"
        )
    L += ["", "## Removals", "", "| clip | source time | what | verdict |", "|---|---|---|---|"]
    for r in res.removals:
        verdict = {
            "right": f"✓ on label {r.label!r}" if r.label else "✓",
            "bad": f"✗ BAD CUT (label {r.label!r})",
            "unlabelled": "✗ no label asks for it",
        }[r.verdict]
        L.append(f"| {r.clip} | {r.start:.2f}–{r.end:.2f}s | {r.reason} | {verdict} |")
    L.append("")
    if labels.ignored:
        L += [
            f"Markers ignored (not named um, dead, cut or keep): {len(labels.ignored)} "
            f"({', '.join(sorted(set(labels.ignored))[:8])})",
            "",
        ]
    if labels.unmatched:
        L += [f"Media in the labels file that is not in this project: {', '.join(labels.unmatched)}", ""]
    return L


def to_dict(res: Result) -> dict:
    return {
        "metrics": res.metrics,
        "labels": [{**asdict(lab), "ok": ok, "detail": d} for lab, ok, d in res.labels],
        "removals": [asdict(r) for r in res.removals],
    }
