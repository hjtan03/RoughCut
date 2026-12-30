"""`roughcut words`: the time of every word, for cuts inside a sentence.

footage.md gives times per line. To start or end an item on a particular word the plan needs that
word's own times: `in` = where the first word you want starts, `out` = where the last one ends.
"""

from __future__ import annotations

import json
import re

from . import taste
from .analyze import Analysis, load_analysis
from .build import Builder, BuildError
from .plan import Plan
from .project import Project, Source
from .timebase import parse_time
from .transcribe import Word, join_words, normalize

TOGETHER = 0.05  # words closer than this are spoken as one: a cut between them can be heard
UNSURE = 0.05  # nobody says a word in less: its times are a guess
MATCHES = 10


def parse_range(text: str) -> tuple[float, float]:
    """ "8-17", "8.5–17", "1:02-1:10": seconds or m:ss, either dash."""
    parts = re.split(r"\s*[-–]\s*", text.strip())
    try:
        a, b = (parse_time(p) for p in parts)
    except ValueError:
        raise ValueError(f'"{text}" is not a range: write it as 8-17 or 1:02-1:10 (source time of the clip)') from None
    if b <= a:
        raise ValueError(f'"{text}" ends before it starts')
    return a, b


def table(proj: Project, src: Source, span: tuple[float, float] | None = None) -> list[str]:
    """One line per word of the clip (or of the words touching `span`), with the values for the plan."""
    a = load_analysis(proj, src)
    lo, hi = span or (0.0, src.info.duration)
    fillers = {normalize(f) for f in taste.settings_for(proj).fillers}
    rows: list[tuple[float, int, str]] = []
    before = 0.0
    for w in a.words:
        if w.end > lo and w.start < hi:
            gap = w.start - before
            notes = "  (filler: tightening cuts it)" if normalize(w.text) in fillers else ""
            notes += "  (times are a guess: listen here)" if w.end - w.start < UNSURE else ""
            shown = f"{gap:5.2f}" if gap >= TOGETHER else "    ·"
            sure = "?" if w.prob < 0.5 else ""
            rows.append((w.start, 1, f"{w.start:8.2f} {w.end:8.2f}  {shown}  {w.text}{sure}{notes}"))
        before = w.end
    if not rows:
        where = f" between {lo:.1f} and {hi:.1f} s" if span else ""
        return [f"{src.id} {src.name}: nobody talks{where}."]
    rows += [(c, 0, f"── camera cut at {c:.2f} ──") for c in a.cut_times if lo < c < hi]
    rows += [
        (s, 0, f"{s:8.2f} {e:8.2f}         ~ filler? (no word on it)")
        for s, e in a.free_hums(fillers)
        if e > lo and s < hi
    ]
    return [
        f"{src.id} {src.name}: use `in` of the first word you want and `out` of the last one.",
        "      in      out   gap  word        (gap = silence before the word; · = none, a cut there can be heard)",
        *(text for _t, _k, text in sorted(rows, key=lambda r: r[:2])),
    ]


def find(words: list[Word], text: str, fillers: set[str]) -> list[tuple[int, int]]:
    """(first, last) word numbers of every place `text` is said. Capitals, punctuation and fillers
    said in between do not matter, and neither does how the recogniser split a number: "1,130" is
    found whether it wrote one word or `1` and `,130`."""
    want = normalize(text).split()
    said = [(part, n) for n, w in enumerate(words) for part in normalize(w.text).split()]
    out: list[tuple[int, int]] = []
    for i in range(len(said)):
        if i and said[i - 1][1] == said[i][1]:
            continue  # only from the start of a word
        k, j = 0, i
        while k < len(want) and j < len(said):
            if said[j][0] == want[k]:
                k += 1
            elif k == 0 or said[j][0] not in fillers:
                break
            j += 1
        if want and k == len(want):
            out.append((said[i][1], said[j - 1][1]))
    return out


def find_lines(proj: Project, sources: list[Source], text: str) -> list[str]:
    """Every place `text` is said: the plan item for exactly those words, and what a build makes of it."""
    settings = taste.settings_for(proj)
    fillers = {normalize(f) for f in settings.fillers}
    out: list[str] = []
    found = 0
    unread = []
    for src in sources:
        try:
            a = load_analysis(proj, src)
        except FileNotFoundError:
            unread.append(src.id)
            continue
        for i, j in find(a.words, text, fillers):
            found += 1
            if found <= MATCHES:
                out += _match(proj, src, a, i, j, settings)
    if found > MATCHES:
        out.append(f"… and {found - MATCHES} more: name a clip, or search for more words")
    if unread:
        out.append(f"not searched, not analysed: {', '.join(unread)}")
    if not found:
        where = sources[0].id if len(sources) == 1 else "any clip"
        raise ValueError(
            f"“{text}” is not in the transcript of {where}. The words are as the recogniser heard them: "
            f"search for fewer words, or list them with `roughcut words {proj.name} <clip>`."
        )
    return out


def _match(proj: Project, src: Source, a: Analysis, i: int, j: int, settings) -> list[str]:
    words = a.words
    first, last = words[i], words[j]
    said = join_words(w.text for w in words[i : j + 1])
    item = {"clip": src.id, "in": round(first.start, 2), "out": round(last.end, 2), "why": said}
    context = join_words(w.text for w in words[max(0, i - 4) : i])
    after = join_words(w.text for w in words[j + 1 : j + 5])
    out = [f"{src.id} {src.name}: …{context} [{said}] {after}…", "  " + json.dumps(item, ensure_ascii=False)]
    try:
        tl = Builder(proj, Plan.from_dict({"items": [item]}), settings=settings).build()
    except BuildError as e:
        if last.end - first.start < max(settings.sliver, 0.2) + 0.05:
            return [*out, f"  ! {last.end - first.start:.2f} s is too short for a shot of its own: add a word"]
        return [*out, *(f"  ! {x}" for x in e.errors)]
    if tl.pieces:
        a0, b0 = tl.pieces[0].src_in, tl.pieces[-1].src_out
        cuts = len(tl.pieces) - 1
        inside = f", {cuts} cut{'s' if cuts != 1 else ''} inside it for pauses and fillers" if cuts else ""
        out.append(f"  builds as {a0:.2f}–{b0:.2f}, {tl.duration:.1f} s{inside}")
    if any(w.end - w.start < UNSURE for w in words[max(0, i - 1) : j + 2]):
        out.append("  ! the recogniser was unsure of the times around here: listen to both ends")
    if i and first.start - words[i - 1].end < TOGETHER:
        out.append(f"  ! “{words[i - 1].text}” runs straight into it: listen to the start")
    if j + 1 < len(words) and words[j + 1].start - last.end < TOGETHER:
        out.append(f"  ! it runs straight into “{words[j + 1].text}”: listen to the end")
    return out
