"""A voiceover recording: hear what was said, find each script line in it, pick the take to use.

The user puts audio in `projects/<name>/voiceover/`: one long take or many files, in any order,
with retakes. RoughCut only reads that folder. `match` writes `projects/<name>/takes.json`, which
says for every line of script.md where its last complete take is, and lists everything that needs
a look: lines that are missing, uncertain or worded differently, and speech that was not used.
Nothing is guessed silently: a take that is used is always named with how sure the match is.

A recording has no camera timecode. Its times are seconds from the start of its own file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import audio as audio_mod
from . import cachefile, loudness, media
from . import transcribe as tr
from .config import Settings
from .project import Project
from .timebase import fmt_seconds
from .voiceover import BLANK, RECORDINGS_DIR, ScriptLine, VoiceLine, spoken_words

log = logging.getLogger("roughcut")

TAKES_NAME = "takes.json"
SCHEMA = "roughcut.takes/1"
CACHE_DIR = "voiceover"
AUDIO_TYPES = frozenset(
    {".wav", ".m4a", ".mp3", ".aif", ".aiff", ".flac", ".caf", ".aac", ".ogg", ".opus", ".mp4", ".mov", ".m4v"}
)

# How a line read aloud is compared with the line as written. A word said differently costs 1, a
# written word left out 1, an extra word in the middle half of that; similarity is 1 - cost / words.
EXTRA_WORD = 0.5
NEAR_WORD = 0.35  # "rained" for "rains", a name the transcript spelt its own way
OK = 0.92  # at or above, and no word added, left out or swapped: the line as written
COMPLETE = 0.72  # at or above: the whole line, in the reader's own words
# Below COMPLETE a take is only used when nothing better exists, and is always listed as uncertain.

PAD_IN, PAD_OUT = 0.10, 0.18  # breath kept before the first and after the last word of a take
ADLIB_AFTER, ADLIB_BEFORE = 0.8, 0.5  # an unscripted aside this close to a take belongs to it
RUN_GAP = 1.0  # unscripted words further apart than this are separate remarks


def folder(proj: Project) -> Path:
    return proj.root / RECORDINGS_DIR


def takes_path(proj: Project) -> Path:
    return proj.root / TAKES_NAME


def files(proj: Project) -> list[Path]:
    """The recordings in the project's voiceover folder."""
    d = folder(proj)
    if not d.is_dir():
        return []
    return sorted(
        p for p in d.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_TYPES and not p.name.startswith(".")
    )


def _key(path: Path) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path.name}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]


def fingerprint(proj: Project) -> str:
    """Changes when a recording is added, removed or replaced."""
    return hashlib.sha1("|".join(_key(p) for p in files(proj)).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- hearing a recording


@dataclass
class Heard:
    """One word of a recording."""

    start: float
    end: float
    text: str
    key: str  # lower case, no punctuation


@dataclass
class Recording:
    path: Path
    name: str
    key: str
    duration: float
    when: str  # when it was recorded, as well as the file says: decides which take is the last
    words: list[Heard] = field(default_factory=list)
    lufs: float | None = None  # loudness of the talking
    peak: float | None = None  # true peak, dBTP


def listen(proj: Project, settings: Settings, force: bool = False) -> list[Recording]:
    """Transcribe every recording (cached by file) and measure how loud the voice is."""
    out = []
    for path in files(proj):
        key = _key(path)
        cache = proj.workspace.cache_dir / CACHE_DIR / key
        info = media.probe(path)
        if not info.has_audio:
            log.warning("%s has no audio in it: skipped", path.name)
            continue
        params = {
            "transcriber": tr.pick_backend(settings),
            "model": settings.whisper_model,
            "language": settings.whisper_language,
        }
        data = None if force else cachefile.read_json(cache / "heard.json")
        if not (isinstance(data, dict) and data.get("params") == params and isinstance(data.get("words"), list)):
            log.info("listening to %s (%.0f s)…", path.name, info.duration)
            wav = media.extract_audio(path, cache / "audio16k.wav")
            feat = audio_mod.analyze_wav(wav)
            vad = audio_mod.intervals(feat.vad, min_len_s=0.2, merge_gap_s=0.3)
            transcript = tr.clean(tr.transcribe(wav, path, settings), vad)
            tr.refit_words(transcript, feat)
            regions = loudness.speech_regions(transcript.spans, vad)
            data = {
                "params": params,
                "words": [[round(w.start, 3), round(w.end, 3), w.text] for w in transcript.words],
                "lufs": loudness.speech_lufs(audio_mod.read_wav(wav), audio_mod.SAMPLE_RATE, regions),
                "peak": media.true_peak(path),
            }
            cachefile.write_json(cache / "heard.json", data)  # (extract_audio made the folder)
            wav.unlink(missing_ok=True)  # only needed to listen once
        out.append(
            Recording(
                path=path,
                name=path.name,
                key=key,
                duration=info.duration,
                when=info.creation_time or "",
                words=[Heard(s, e, t, tr.normalize(t)) for s, e, t in data["words"] if tr.normalize(t)],
                lufs=data.get("lufs"),
                peak=data.get("peak"),
            )
        )
    out.sort(key=lambda r: (r.when, r.name))
    return out


# ---------------------------------------------------------------- finding the lines


@dataclass
class Take:
    """One reading of one line."""

    line: int
    rec: int  # which recording
    first: int  # its first and last word in that recording
    last: int
    similarity: float
    changes: list[str] = field(default_factory=list)  # words added, left out or swapped, for a person

    @property
    def state(self) -> str:
        """`ok`: the line as written (a word the recogniser spelt its own way does not count).
        `changed`: the whole line, with words of the reader's own. `uncertain`: so different that it
        may not be this line at all; used only because nothing better was found."""
        if self.similarity < COMPLETE:
            return "uncertain"
        return "changed" if self.changes or self.similarity < OK else "ok"

    @property
    def complete(self) -> bool:
        return self.similarity >= COMPLETE


@dataclass
class Unused:
    """Speech that is in no take that is used."""

    rec: int
    first: int
    last: int
    why: str


@dataclass
class Matched:
    """What `match` found: the take to use for each line, every other take, and what was left over."""

    chosen: dict[int, Take]
    takes: dict[int, list[Take]]  # every reading of a line, in the order recorded
    missing: list[int]
    unused: list[Unused]
    adlibs: dict[int, str]  # line -> the unscripted words kept with its take


_MORE_DIGITS = re.compile(r"^[,.]\d")


def word_tokens(words: list[Heard]) -> list[list[str]]:
    """Each heard word as it is said, for comparing with the script ("3,000" is two words). A
    recogniser sometimes writes one number as two words, `10` and `,000`: they are read together, and
    the second keeps the number's last word, so a take that ends on the number ends after all of it."""
    out: list[list[str]] = []
    k = 0
    while k < len(words):
        run = [words[k]]
        while (
            k + len(run) < len(words) and run[-1].text[-1:].isdigit() and _MORE_DIGITS.match(words[k + len(run)].text)
        ):
            run.append(words[k + len(run)])
        said = tr.spoken_tokens("".join(w.text for w in run)) or [words[k].key]
        # Spread over the words of the run: one each from the end, the first word takes the rest.
        tail = min(len(run) - 1, max(0, len(said) - 1))
        parts = [said[: len(said) - tail]] + [[t] for t in said[len(said) - tail :]]
        out += parts + [[] for _ in range(len(run) - len(parts))]
        k += len(run)
    return out


def line_tokens(text: str) -> list[str]:
    return tr.spoken_tokens(BLANK.sub(" ", text))


def differences(line: list[str], heard: list[str]) -> list[str]:
    """How a reading differs from the line in whole words, for a person: what was added, left out or
    swapped. A word heard nearly as written ("Wenno" for "Ueno"), or one word heard as two
    ("hand carts"), is the recogniser's spelling and is not listed."""
    out: list[str] = []
    for op, a0, a1, b0, b1 in SequenceMatcher(None, line, heard, autojunk=False).get_opcodes():
        wrote, said = line[a0:a1], heard[b0:b1]
        if op == "equal":
            continue
        if op == "replace":
            if len(wrote) == len(said) and all(_cost(w, s) < 1.0 for w, s in zip(wrote, said)):
                continue
            if _joined("".join(wrote), "".join(said)) < 1.0 or _joined("".join(said), "".join(wrote)) < 1.0:
                continue
            out.append(f"“{' '.join(wrote)}” → “{' '.join(said)}”")
        elif op == "delete":
            out.append(f"left out “{' '.join(wrote)}”")
        else:
            out.append(f"added “{' '.join(said)}”")
    return out


_near: dict[tuple[str, str], float] = {}


def _cost(a: str, b: str) -> float:
    """What it costs to hear `b` where `a` was written."""
    if a == b:
        return 0.0
    hit = _near.get((a, b))
    if hit is None:
        close = len(a) >= 4 and len(b) >= 3 and SequenceMatcher(None, a, b).ratio() >= 0.75
        hit = _near[(a, b)] = NEAR_WORD if close else 1.0
    return hit


def _joined(one: str, two: str) -> float:
    """What it costs to hear the two words `two` (run together here) where the one word `one` was
    written, or the other way round. Stricter than `_cost`: "it had" is not "had"."""
    if one == two:
        return 0.0
    return NEAR_WORD if len(one) >= 6 and SequenceMatcher(None, one, two).ratio() >= 0.85 else 1.5


def _allowed(n: int) -> float:
    """How much a reading of an `n`-word line may differ and still be a candidate. Short lines get
    little room: two words out of three is not that line."""
    return max(0.0, min(0.45 * n, n - 2.0))


def find(line: list[str], heard: list[str]) -> list[tuple[int, int, float]]:
    """Every place `line` is read in `heard`: (first word, last word, cost), no two overlapping,
    best first. The whole line must be there; words before and after it are free."""
    m, n = len(line), len(heard)
    if not m or not n:
        return []
    cost = [0.0] * (n + 1)  # for the part of the line read so far, ending at each heard word
    start = list(range(n + 1))  # where that reading began
    before: tuple[list[float], list[int]] | None = None  # the same, one written word earlier
    for i in range(1, m + 1):
        word = line[i - 1]
        new_cost, new_start = [float(i)] * (n + 1), [0] * (n + 1)
        for j in range(1, n + 1):
            best, begun = cost[j - 1] + _cost(word, heard[j - 1]), start[j - 1]
            if cost[j] + 1.0 < best:  # the written word was not said
                best, begun = cost[j] + 1.0, start[j]
            if new_cost[j - 1] + EXTRA_WORD < best:  # an extra word was said
                best, begun = new_cost[j - 1] + EXTRA_WORD, new_start[j - 1]
            if j >= 2:  # one written word heard as two: "handcarts" as "hand carts"
                joined = cost[j - 2] + _joined(word, heard[j - 2] + heard[j - 1])
                if joined < best:
                    best, begun = joined, start[j - 2]
            if before is not None:  # two written words heard as one
                joined = before[0][j - 1] + _joined(heard[j - 1], line[i - 2] + word)
                if joined < best:
                    best, begun = joined, before[1][j - 1]
            new_cost[j], new_start[j] = best, begun
        before = (cost, start)
        cost, start = new_cost, new_start
    limit = _allowed(m)
    ends = sorted((cost[j], start[j], j - 1) for j in range(1, n + 1) if cost[j] <= limit + 1e-9 and start[j] < j)
    found: list[tuple[int, int, float]] = []
    for c, a, b in ends:
        # A reading that stops before the end of the line is a false start, however much of the line
        # it got through; one that begins in the middle is not this line either.
        edge = 1 if m <= 4 else 2  # how far from each end of the line the reading may begin and stop
        # (A written word heard as two, "hand carts", begins or ends the reading as well as one word does.)
        whole = (
            any(_cost(w, heard[a]) < 1.0 for w in line[:edge])
            or (a < b and any(_joined(w, heard[a] + heard[a + 1]) < 1.0 for w in line[:edge]))
        ) and (
            any(_cost(w, heard[b]) < 1.0 for w in line[-edge:])
            or (a < b and any(_joined(w, heard[b - 1] + heard[b]) < 1.0 for w in line[-edge:]))
        )
        if whole and all(b < fa or a > fb for fa, fb, _ in found):
            found.append((a, b, c))
    return found


def match(script: list[ScriptLine], recordings: list[Recording]) -> Matched:
    """Find every reading of every line, and choose the last complete one of each."""
    lines = {ln.number: line_tokens(ln.text) for ln in script}
    candidates: list[Take] = []
    spoken: dict[int, list[list[str]]] = {}
    for r, rec in enumerate(recordings):
        spoken[r] = word_tokens(rec.words)
        owner = [k for k, said in enumerate(spoken[r]) for _ in said]  # the word each token is part of
        heard = [t for said in spoken[r] for t in said]
        for number, tokens in lines.items():
            for a, b, c in find(tokens, heard):
                take = Take(number, r, owner[a], owner[b], round(1.0 - c / len(tokens), 3))
                take.changes = differences(tokens, heard[a : b + 1])
                candidates.append(take)

    # Two lines may both look like the same stretch of speech. The better match has it.
    taken: dict[int, list[tuple[int, int, int]]] = {}  # recording -> (first, last, line)
    takes: dict[int, list[Take]] = {n: [] for n in lines}
    for t in sorted(candidates, key=lambda t: (-t.similarity, -(t.last - t.first), t.rec, t.first)):
        if all(t.last < a or t.first > b for a, b, _ in taken.get(t.rec, [])):
            taken.setdefault(t.rec, []).append((t.first, t.last, t.line))
            takes[t.line].append(t)
    for readings in takes.values():
        readings.sort(key=lambda t: (t.rec, t.first))

    chosen: dict[int, Take] = {}
    for number, readings in takes.items():
        complete = [t for t in readings if t.complete]
        if complete:
            chosen[number] = complete[-1]
        elif readings:
            chosen[number] = readings[-1]
    missing = [n for n in lines if n not in chosen and lines[n]]

    # What is left: false starts, asides, anything else that was said.
    unused: list[Unused] = []
    adlibs: dict[int, str] = {}
    for r, rec in enumerate(recordings):
        free = [True] * len(rec.words)
        for a, b, _ in taken.get(r, []):
            free[a : b + 1] = [False] * (b + 1 - a)
        k = 0
        while k < len(rec.words):
            if not free[k]:
                k += 1
                continue
            a = k
            while k + 1 < len(rec.words) and free[k + 1] and rec.words[k + 1].start - rec.words[k].end < RUN_GAP:
                k += 1
            b, k = k, k + 1
            said = [t for part in spoken[r][a : b + 1] for t in part]
            if all(w in FILLERS for w in said):
                continue
            begun = _false_start(said, lines)
            if begun:
                unused.append(Unused(r, a, b, f"a false start of line {begun}"))
                continue
            after = next((t for t in chosen.values() if t.rec == r and t.last == a - 1), None)
            before = next((t for t in chosen.values() if t.rec == r and t.first == b + 1), None)
            text = tr.join_words(w.text for w in rec.words[a : b + 1])
            if after and rec.words[a].start - rec.words[a - 1].end <= ADLIB_AFTER:
                after.last = b
                adlibs[after.line] = (adlibs.get(after.line, "") + " " + text).strip()
            elif before and rec.words[b + 1].start - rec.words[b].end <= ADLIB_BEFORE:
                before.first = a
                adlibs[before.line] = (text + " " + adlibs.get(before.line, "")).strip()
            else:
                unused.append(Unused(r, a, b, "not in the script"))
    for number, readings in takes.items():
        for t in readings:
            if t is not chosen.get(number):
                why = (
                    "an earlier take"
                    if (t.rec, t.first) < (chosen[number].rec, chosen[number].first)
                    else "a later try"
                )
                unused.append(Unused(t.rec, t.first, t.last, f"{why} of line {number}"))
    unused.sort(key=lambda u: (u.rec, u.first))
    return Matched(chosen, takes, missing, unused, adlibs)


FILLERS = frozenset({"um", "uh", "er", "erm", "hmm", "mm", "ah", "uhm", "okay", "ok", "right", "so"})


def _false_start(said: list[str], lines: dict[int, list[str]]) -> int:
    """The line these words are the beginning of, if they are the beginning of one: at least two
    words, and most of what was said. 0 if not."""
    best, best_n = 0, 0
    for number, tokens in lines.items():
        n = 0
        for a, b in zip(said, tokens):
            if _cost(b, a) >= 1.0:
                break
            n += 1
        if n > best_n:
            best, best_n = number, n
    return best if best_n >= 2 and best_n >= 0.6 * len(said) else 0


# ---------------------------------------------------------------- takes.json


def _span(rec: Recording, first: int, last: int) -> tuple[float, float]:
    """The audio of words first..last with a breath on each side, never into a neighbouring word."""
    a, b = rec.words[first].start, rec.words[last].end
    lo = rec.words[first - 1].end if first > 0 else 0.0
    hi = rec.words[last + 1].start if last + 1 < len(rec.words) else rec.duration
    return round(max(0.0, lo + (a - lo) * 0.25, a - PAD_IN), 3), round(
        min(rec.duration, hi - (hi - b) * 0.25, b + PAD_OUT), 3
    )


def _text_stamp(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode()).hexdigest()[:10]


def to_json(script: list[ScriptLine], recordings: list[Recording], found: Matched, proj: Project) -> dict[str, Any]:
    by_number = {ln.number: ln for ln in script}
    lines: dict[str, Any] = {}
    for number, ln in by_number.items():
        take = found.chosen.get(number)
        if take is None:
            lines[str(number)] = {"state": "missing", "text": _text_stamp(ln.text)}
            continue
        rec = recordings[take.rec]
        t_in, t_out = _span(rec, take.first, take.last)
        lines[str(number)] = {
            "state": take.state,
            "text": _text_stamp(ln.text),
            "file": rec.name,
            "in": t_in,
            "out": t_out,
            "similarity": take.similarity,
            "heard": tr.join_words(w.text for w in rec.words[take.first : take.last + 1]),
            "takes": len(found.takes[number]),
            **({"changes": take.changes} if take.changes else {}),
            **({"adlib": found.adlibs[number]} if number in found.adlibs else {}),
            "words": [
                [round(max(0.0, w.start - t_in), 3), round(w.end - t_in, 3), w.text]
                for w in rec.words[take.first : take.last + 1]
            ],
        }
    return {
        "schema": SCHEMA,
        "recordings": fingerprint(proj),
        "files": [
            {
                "file": r.name,
                "key": r.key,
                "seconds": round(r.duration, 2),
                "words": len(r.words),
                "lufs": r.lufs,
                "peak": r.peak,
            }
            for r in recordings
        ],
        "lines": lines,
        "unused": [
            {
                "file": recordings[u.rec].name,
                "in": round(recordings[u.rec].words[u.first].start, 2),
                "out": round(recordings[u.rec].words[u.last].end, 2),
                "heard": tr.join_words(w.text for w in recordings[u.rec].words[u.first : u.last + 1]),
                "why": u.why,
            }
            for u in found.unused
        ],
    }


def load(proj: Project) -> dict[str, Any] | None:
    """takes.json, or None when no recording has been matched (or the file is not ours)."""
    data = cachefile.read_json(takes_path(proj))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("lines"), dict):
        return None
    return data


def is_current(proj: Project, takes: dict[str, Any]) -> bool:
    """Whether takes.json was made from the recordings that are in the folder now."""
    return takes.get("recordings") == fingerprint(proj)


def summary(script: list[ScriptLine], takes: dict[str, Any], wpm: float | None = None) -> list[str]:
    """What the match found, for a person: one line of totals, then everything that needs a look."""
    by = {ln.number: ln for ln in script}
    rows = {int(n): row for n, row in takes["lines"].items() if int(n) in by}
    count = {s: sum(1 for r in rows.values() if r["state"] == s) for s in ("ok", "changed", "uncertain", "missing")}
    files_ = takes.get("files", [])
    out = [
        f"{len(files_)} recording{'s' if len(files_) != 1 else ''}, {len(rows)} lines: {count['ok']} as written, "
        f"{count['changed']} worded differently, {count['uncertain']} uncertain, {count['missing']} missing"
    ]
    for state, head in (
        ("missing", "Missing (not found in any recording):"),
        ("uncertain", "Uncertain (used, but check that it is the right line):"),
        ("changed", "Worded differently (used as you said it):"),
    ):
        some = [(n, r) for n, r in sorted(rows.items()) if r["state"] == state]
        if not some:
            continue
        out += ["", head]
        for n, r in some:
            out.append(f"  {n}. {by[n].text}")
            if state != "missing":
                out.append(
                    f"     heard: “{r['heard']}”  ({r['file']} {_clock(r['in'])}, {round(r['similarity'] * 100)}% alike)"
                )
                if r.get("changes"):
                    out.append(f"     differs: {'; '.join(r['changes'])}")
    asides = [(n, r) for n, r in sorted(rows.items()) if r.get("adlib")]
    if asides:
        out += ["", "Ad-libs kept with their line:"] + [f"  {n}. “{r['adlib']}”" for n, r in asides]
    retaken = [(n, r) for n, r in sorted(rows.items()) if r.get("takes", 1) > 1]
    if retaken:
        out += [
            "",
            "Retakes (the last complete one is used): " + ", ".join(f"line {n} ×{r['takes']}" for n, r in retaken),
        ]
    begun = sorted(
        {u["why"].rsplit(" ", 1)[-1] for u in takes.get("unused", []) if u["why"].startswith("a false start")}
    )
    if begun:
        out += ["", "False starts left out: line " + ", ".join(sorted(begun, key=int))]
    rest = [u for u in takes.get("unused", []) if not u["why"].startswith(("an earlier take", "a false start"))]
    if rest:
        out += ["", "Said but not used (a whole sentence of your own: say if it should go in):"]
        out += [f"  {u['file']} {_clock(u['in'])}: “{u['heard']}” ({u['why']})" for u in rest]
    out += pace_lines(script, takes, wpm)
    return out


def reading_pace(script: list[ScriptLine], takes: dict[str, Any]) -> tuple[float, float] | None:
    """(seconds of voice used, words a minute the lines were read at), or None with nothing matched."""
    by = {str(ln.number): ln for ln in script}
    rows = [(by[n], r) for n, r in takes["lines"].items() if n in by and r.get("state") != "missing"]
    seconds = sum(r["out"] - r["in"] for _, r in rows)
    words = sum(spoken_words(ln.text) for ln, _ in rows)
    if seconds <= 0 or not words:
        return None
    return seconds, words / seconds * 60.0


def pace_lines(script: list[ScriptLine], takes: dict[str, Any], wpm: float | None = None) -> list[str]:
    """How fast the lines were really read, so the next first pass keeps the right time for them."""
    pace = reading_pace(script, takes)
    if pace is None:
        return []
    seconds, rate = pace
    line = f"{fmt_seconds(seconds)} of voice, read at about {round(rate / 5) * 5:g} words a minute"
    if wpm and abs(rate - wpm) > 0.15 * wpm:
        line += (
            f" (the first pass kept time for {wpm:g}: `voiceover_wpm = {round(rate / 5) * 5:g}` in roughcut.toml "
            "makes the next one fit your reading)"
        )
    return ["", line]


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def run(proj: Project, script: list[ScriptLine], settings: Settings, force: bool = False) -> dict[str, Any]:
    """Listen to the recordings, match them to the script, write takes.json."""
    recordings = listen(proj, settings, force)
    data = to_json(script, recordings, match(script, recordings), proj)
    cachefile.write_text(takes_path(proj), json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    return data


def apply(proj: Project, lines: dict[int, VoiceLine], settings: Settings) -> None:
    """Give each line its take from takes.json: the time it really takes, and where its audio is.

    Once a recording has been matched, a line nobody read is left out of the edit (its pictures go,
    the gap closes) unless the plan shows it as a card. A line whose recording has gone or changed
    since goes back to its reserved time, and says so."""
    takes = load(proj)
    if takes is None:
        return
    here = {p.name: p for p in files(proj)}
    known = {f.get("file"): f for f in takes.get("files", []) if isinstance(f, dict)}
    again = f"`roughcut voiceover match {proj.name}`"
    for number, ln in lines.items():
        row = takes["lines"].get(str(number))
        if not isinstance(row, dict):
            ln.problem = f"script line {number} is new since the recording was matched: {again} looks for it"
            continue
        reworded = row.get("text") != _text_stamp(ln.text)
        if row.get("state") == "missing":
            if reworded:
                ln.problem = (
                    f"script line {number} was changed after the recording was matched: {again} looks for it again"
                )
            elif ln.use == "voice":
                ln.use, ln.unrecorded = "skip", True
            continue
        if ln.use != "voice":
            continue  # the plan shows it as a card, or leaves it out: that stands
        path, meta = here.get(row.get("file", "")), known.get(row.get("file"))
        if path is None or meta is None or _key(path) != meta.get("key"):
            ln.problem = (
                f"the recording of line {number} ({row.get('file')}) has gone or changed since it was matched, "
                f"so the line has its reserved time again: {again}"
            )
            continue
        ln.state, ln.file, ln.file_in = "recorded", path, float(row["in"])
        ln.seconds = round(float(row["out"]) - float(row["in"]), 3)
        ln.words = [(float(s), float(e), str(t)) for s, e, t in row.get("words", [])]
        ln.match, ln.heard = str(row.get("state", "ok")), str(row.get("heard", ""))
        if settings.normalize_loudness:
            ln.gain_db, held = loudness.gain_for(
                meta.get("lufs"),
                settings.loudness_target,
                settings.loudness_max_gain,
                meta.get("peak"),
                settings.loudness_peak_ceiling,
            )
            if held and meta.get("lufs") is not None:
                ln.quiet_by = round(settings.loudness_target - (float(meta["lufs"]) + ln.gain_db), 1)
        if reworded:
            ln.problem = (
                f"script line {number} was reworded after it was recorded: the recording is used as it was read "
                f"({again} compares them again)"
            )
