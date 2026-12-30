"""Your taste: what the references measure, plus the rules you (or Claude, with your OK) add.

taste/taste.json
{
  "rules": [
    {"id": "r1", "text": "captions small, lowercase, only for lines worth reading",
     "key": "captions.mode", "value": "spoken", "source": "user", "added": "2026-12-11"},
    {"id": "r2", "text": "keep shots short in montages", "key": "pacing.median_shot", "value": 2.2, ...}
  ],
  "label_styles": {"place": {"font": "Playfair Display Italic", "size": 0.05}}
}

Rules with a `key` override the reference-derived targets and some build settings
(punch scale, pause length, caption length). Rules without a key are guidance
Claude reads before every edit. Newer rules replace older ones with the same key;
`roughcut taste lint` reports any conflicts.

A rule about something an edit is measured on can give a range instead of one number
(`"range": [70, 80]`; `value` is then its middle), and can be for one way of editing only
(`"only": "voiceover"`): an edit made the other way is not checked against that key at all,
not against the references' number either.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from . import cachefile
from .config import Settings, Workspace
from .metrics import AUDIO_KEYS, METRICS

# Keys a rule can set, beyond the measured metrics.
EXTRA_KEYS: dict[str, str] = {
    "captions.mode": '"spoken" (subtitle every spoken line), "none", or "diary" (a few written notes)',
    "captions.case": '"lower" or "as-is"',
    "captions.max_words": "words per caption line",
    "tighten.min_pause": "remove pauses at least this long (s) inside talking",
    "tighten.pause_keep": "breath kept on each side of a removed pause (s)",
    "pacing.max_hold": "longest a single shot should stay on screen (s)",
    "pacing.broll_max": "longest b-roll shot the draft keeps (s)",
    "structure.teaser": "true/false: open with a teaser of the best moments",
    "structure.length_min": "target length of the finished vlog (minutes)",
    "music.gain_db": "music level under talking (dB)",
    "audio.dialogue_lufs": "loudness dialogue is levelled to, per clip (LUFS, default -16)",
}

MODES = ("voiceover", "no-voiceover")  # the two ways to edit; the same names as roughcut.mode

SETTINGS_MAP = {
    "punch.scale": "punch_scale",
    "tighten.min_pause": "min_pause",
    "tighten.pause_keep": "pause_keep",
    "captions.max_words": "captions_max_words",
    "pacing.broll_max": "broll_max",
    "audio.dialogue_lufs": "loudness_target",
}


# What an edit is measured on and compared with: only these can have a range or be for one way of
# editing. A setting (the punch scale) is one number for every edit, and the loudness and music
# targets are advice for the mix in Resolve, not something the plan is checked against.
CHECKED = {k for k in METRICS if k not in SETTINGS_MAP and k not in AUDIO_KEYS}


def taste_file(ws: Workspace) -> Path:
    return ws.taste_dir / "taste.json"


def load(ws: Workspace) -> dict:
    f = taste_file(ws)
    if f.is_file():
        fix = "Fix the file, or move it away to start with an empty taste."
        data = cachefile.load_object(f, fix)
        rules, styles = data.get("rules", []), data.get("label_styles", {})
        if not (isinstance(rules, list) and all(isinstance(r, dict) for r in rules) and isinstance(styles, dict)):
            raise ValueError(f"{f} is not what RoughCut writes there. {fix}")
        return data
    return {"rules": [], "label_styles": {}}


def save(ws: Workspace, data: dict) -> None:
    cachefile.write_text(taste_file(ws), json.dumps(data, indent=1, ensure_ascii=False))


def known_keys() -> set[str]:
    return set(METRICS) | set(EXTRA_KEYS)


def add_rule(
    ws: Workspace,
    text: str,
    key: str | None = None,
    value: Any = None,
    source: str = "user",
    replaces: list[str] | None = None,
    span: tuple[float, float] | None = None,
    only: str | None = None,
) -> dict:
    data = load(ws)
    if key and key not in known_keys():
        raise ValueError(f"unknown key {key!r}. Known keys:\n  " + "\n  ".join(sorted(known_keys())))
    if span is not None or only is not None:
        if key not in CHECKED:
            raise ValueError(
                "a range, or a rule for one way of editing only, needs a key an edit is measured on:\n  "
                + "\n  ".join(sorted(CHECKED))
            )
        if only is not None and only not in MODES:
            raise ValueError(f"only: {' or '.join(MODES)}, not {only!r}")
    if span is not None:
        lo, hi = span
        if not lo < hi:
            raise ValueError(f"a range runs from the lower number to the higher one, not {lo:g} to {hi:g}")
        if value is None:
            value = round((lo + hi) / 2, 3)
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"the value {value!r} is not inside the range {lo:g} to {hi:g}")
    if key and value is None:
        raise ValueError("a rule with a key needs a value")
    n = max((int(r["id"][1:]) for r in data["rules"] if r["id"][1:].isdigit()), default=0) + 1
    rule: dict[str, Any] = {"id": f"r{n}", "text": text, "source": source, "added": date.today().isoformat()}
    if key:
        rule.update(key=key, value=value)
    if span is not None:
        rule["range"] = [span[0], span[1]]
    if only is not None:
        rule["only"] = only
    replaced = set(replaces or [])
    if key:  # a newer rule with the same key retires the older one
        replaced |= {r["id"] for r in data["rules"] if r.get("key") == key and r.get("active", True)}
    for r in data["rules"]:
        if r["id"] in replaced:
            r["active"] = False
            r["replaced_by"] = rule["id"]
    data["rules"].append(rule)
    save(ws, data)
    return rule


def remove_rule(ws: Workspace, rid: str) -> None:
    data = load(ws)
    before = len(data["rules"])
    data["rules"] = [r for r in data["rules"] if r["id"] != rid]
    if len(data["rules"]) == before:
        raise KeyError(f"no rule {rid}")
    save(ws, data)


def set_style(ws: Workspace, name: str, style: dict) -> None:
    from .overlays import resolve_style

    resolve_style({"preset": name, **style} if name in _presets() else style)  # raises on bad keys
    data = load(ws)
    data.setdefault("label_styles", {})[name] = style
    save(ws, data)


def _presets() -> set[str]:
    from .overlays import PRESETS

    return set(PRESETS)


def active_rules(data: dict) -> list[dict]:
    return [r for r in data.get("rules", []) if r.get("active", True)]


def profile(ws: Workspace) -> dict:
    f = ws.taste_dir / "profile.json"
    return json.loads(f.read_text()) if f.is_file() else {"targets": {}, "references": []}


def _span(rule: dict) -> tuple[float, float] | None:
    r = rule.get("range")
    if not isinstance(r, list) or len(r) != 2:
        return None
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in r):
        return None
    return (float(r[0]), float(r[1])) if r[0] < r[1] else None


def scope(rule: dict) -> str:
    """How a rule's target reads: "70–80, voiceover edits only"."""
    span, only = _span(rule), rule.get("only")
    what = f"{span[0]:g}–{span[1]:g}" if span else f"{rule.get('value')}"
    return what + (f", {only} edits only" if only in MODES else "")


def effective(ws: Workspace, mode: str | None = None) -> dict:
    """Targets from references, overridden by keyed rules (newest wins).

    `mode`: how the edit being checked is made. A rule that is for the other way of editing takes
    its key out of the check altogether (`unchecked` says why). Without a mode, for showing the
    taste as a whole, every rule counts."""
    prof = profile(ws)
    targets: dict[str, Any] = dict(prof.get("targets", {}))
    origin = dict.fromkeys(targets, "references")
    ranges: dict[str, list[float]] = {}
    unchecked: dict[str, str] = {}
    for r in active_rules(load(ws)):
        key = r.get("key")
        if not key:
            continue
        ranges.pop(key, None)
        unchecked.pop(key, None)
        only = r.get("only") if r.get("only") in MODES else None
        if only and mode in MODES and mode != only:
            targets.pop(key, None)
            origin.pop(key, None)
            unchecked[key] = f"not checked in a {mode} edit: rule {r['id']} is for {only} edits"
            continue
        targets[key] = r["value"]
        origin[key] = f"rule {r['id']}"
        span = _span(r)
        if span:
            ranges[key] = [span[0], span[1]]
    return {
        "targets": targets,
        "origin": origin,
        "ranges": ranges,
        "unchecked": unchecked,
        "references": prof.get("references", []),
    }


def apply_to_settings(ws: Workspace, settings: Settings) -> Settings:
    eff = effective(ws)["targets"]
    overrides = {}
    for key, attr in SETTINGS_MAP.items():
        v = eff.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            overrides[attr] = int(v) if attr == "captions_max_words" else float(v)
    return settings.merged(overrides)


def settings_for(project) -> Settings:
    """The settings an edit of this project really runs with: roughcut.toml with the taste rules
    that set one of them on top. Everything that decides what gets cut or picked (build, check,
    eval, draft, the b-roll list) asks here, so they cannot disagree about a rule."""
    ws = project.workspace
    return apply_to_settings(ws, ws.settings)


def lint(ws: Workspace) -> list[str]:
    from .style import list_refs

    issues = []
    data = load(ws)
    rules = active_rules(data)
    by_key: dict[str, list[dict]] = {}
    for r in rules:
        if r.get("key"):
            by_key.setdefault(r["key"], []).append(r)
            if r["key"] not in known_keys():
                issues.append(f"{r['id']}: unknown key {r['key']!r}")
    for r in rules:
        if "range" in r and (_span(r) is None or r.get("key") not in CHECKED):
            issues.append(f"{r['id']}: its range is not two numbers, low then high, for a key an edit is measured on")
        elif "range" in r and not r["range"][0] <= r.get("value", r["range"][0]) <= r["range"][1]:
            issues.append(f"{r['id']}: its value {r.get('value')} is outside its range")
        if "only" in r and (r["only"] not in MODES or r.get("key") not in CHECKED):
            issues.append(
                f"{r['id']}: only {r['only']!r} is not {' or '.join(MODES)}, for a key an edit is measured on"
            )
    for key, rs in by_key.items():
        if len(rs) > 1:
            issues.append(
                f"{key}: {len(rs)} active rules ({', '.join(r['id'] for r in rs)}); "
                f"the newest ({rs[-1]['id']}) wins. Remove or replace the others."
            )
    texts: dict[str, str] = {}
    for r in rules:
        norm = " ".join(r["text"].lower().split())
        if norm in texts:
            issues.append(f"{r['id']}: same text as {texts[norm]}")
        texts[norm] = r["id"]
    for name, st in (data.get("label_styles") or {}).items():
        try:
            from .overlays import resolve_style

            resolve_style(st if name not in _presets() else {"preset": name, **st})
        except ValueError as e:
            issues.append(f"label style {name!r}: {e}")
    refs = list_refs(ws)
    for r in refs:
        if not r["notes_filled"]:
            issues.append(
                f"reference {r['slug']}: notes.md is still the empty template (look at its sheets and fill it in)"
            )
        if not r["metrics"]:
            issues.append(f"reference {r['slug']}: no metrics; re-run `roughcut style add` for it")
    if refs and not (ws.taste_dir / "profile.json").is_file():
        issues.append("references exist but no profile yet: run `roughcut style build`")
    elif refs:
        prof_refs = {x["slug"] for x in profile(ws).get("references", [])}
        missing = {r["slug"] for r in refs} - prof_refs
        if missing:
            issues.append(f"profile is out of date (missing {', '.join(sorted(missing))}): run `roughcut style build`")
    return issues
