"""A heuristic first plan, made without any AI judgement.

It is a sensible starting point (and the whole edit for `roughcut process`):
- talking: every utterance kept, earlier takes of a repeated line dropped (the last take wins),
  pauses/fillers removed by the build engine;
- b-roll: each shot trimmed to its steadiest few seconds; very dark or very short shots skipped.

Everything it skips is listed under "rejected" in the plan, so nothing disappears silently.
"""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from .analyze import Analysis, analysis_error, load_analysis
from .broll import candidates
from .config import Settings
from .pack import utterances
from .plan import SCHEMA
from .project import Project
from .scenes import scene_of, scenes_for
from .taste import settings_for
from .transcribe import Word, join_words, normalize


@dataclass
class Take:
    words: list[Word]
    norm: list[str]

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end

    @property
    def text(self) -> str:
        return join_words(w.text for w in self.words)


def _takes(a: Analysis, fillers: set[str]) -> list[Take]:
    out = []
    for utt in utterances(a.words, a.transcript.segments):
        for part in _restarts(utt, fillers):
            norm = [n for n in (normalize(w.text) for w in part) if n and n not in fillers]
            if norm:
                out.append(Take(part, norm))
    return out


RESTART_HEAD = 2  # words a sentence shares with the one before it to be looked at as a second try


def _restarts(utt: list[Word], fillers: set[str]) -> list[list[Word]]:
    """`utt` cut where the speaker starts the sentence again without a pause ("So the first thing
    we are going to. So the first thing I learned is…"): each try becomes a take of its own, so the
    abandoned one can be told from the real line. Anything else stays one take."""
    sentences: list[list[Word]] = [[]]
    for w in utt:
        sentences[-1].append(w)
        if w.text.rstrip().endswith((".", "?", "!", "…")):
            sentences.append([])
    sentences = [s for s in sentences if s]

    def head(s: list[Word]) -> list[str]:
        return [n for n in (normalize(w.text) for w in s) if n and n not in fillers][:RESTART_HEAD]

    out: list[list[Word]] = [sentences[0]]
    for prev, s in zip(sentences, sentences[1:]):
        if len(head(s)) == RESTART_HEAD and head(prev) == head(s):
            out.append(list(s))
        else:
            out[-1] = out[-1] + s
    return out


_CONTRACTIONS = {
    "gonna": "going to",
    "wanna": "want to",
    "gotta": "got to",
    "kinda": "kind of",
    "lemme": "let me",
    "gimme": "give me",
    "ya": "you",
    "cuz": "because",
    "'cause": "because",
}


def _expand(words: list[str]) -> list[str]:
    out: list[str] = []
    for w in words:
        out += _CONTRACTIONS.get(w, w).split()
    return out


def _lcs_ends_matched(a: list[str], b: list[str]) -> tuple[int, bool]:
    """Longest common subsequence of words, and whether a's last word is part of it."""
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if a[i] == b[j] else max(dp[i + 1][j], dp[i][j + 1])
    # Walk the alignment to see whether a[-1] is matched.
    i = j = 0
    last_matched = False
    while i < n and j < m:
        if a[i] == b[j]:
            last_matched = i == n - 1
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return dp[0][0], last_matched


# Words a finished sentence does not end on: after one of these the speaker broke off.
OPEN_ENDS = frozenset(
    "a an the to of in on at for with from into and but or so because if when "
    "is are was were am be been i we they he she my our your their very really".split()
)
RESTART_SHARED = 3  # words two tries share at the start before the first one counts as broken off


def _broke_off(early: list[str], late: list[str]) -> bool:
    """`early` starts like `late`, goes another way and stops mid-thought: "so the first thing we are
    going to" before "so the first thing I learned is…". Two finished sentences with the same opening
    ("we went to the beach", "we went to the museum") are not this."""
    shared = 0
    while shared < min(len(early), len(late)) and early[shared] == late[shared]:
        shared += 1
    return RESTART_SHARED <= shared < len(early) and early[-1] in OPEN_ENDS


def retake_score(early: list[str], late: list[str]) -> float:
    """How likely `early` is an abandoned or earlier attempt at the line `late` (0..1)."""
    early, late = _expand(early), _expand(late)
    if not early or not late:
        return 0.0
    n = len(early)
    # The later attempt is a fragment of the earlier line: the complete earlier line stays.
    if len(late) < n and early[: len(late)] == late:
        return 0.0
    # False start: the early take is the beginning of the later one ("so today we're going to" -> full line).
    # Two-word heads only count when the later line is clearly longer ("let's go" twice is not a retake).
    if n <= len(late) and (n >= 3 or (n == 2 and len(late) >= n + 3)):
        if early[:-1] == late[: n - 1] and (late[n - 1].startswith(early[-1]) or early[-1] == late[n - 1]):
            return 1.0
    if n < 3:
        return 0.0
    if _broke_off(early, late):
        return 1.0
    # The same line again with small changes: (almost) every word of the early take, including its
    # final content word, appears in order in the later take.
    common, last_ok = _lcs_ends_matched(early, late)
    coverage = common / n
    if len(late) >= n - 1 and last_ok and len(late) <= 2 * n + 2:
        score = coverage
    else:
        score = coverage * 0.75
    # ASR spelling noise on a near-identical line ("i've" vs "ive"): character similarity as a backstop.
    if abs(len(late) - n) <= 1:
        score = max(score, fuzz.ratio(" ".join(early), " ".join(late)) / 100.0 * (0.98 if last_ok else 0.85))
    return min(1.0, score)


def find_retakes(takes: list[Take], s: Settings) -> dict[int, tuple[int, float]]:
    """Map earlier take index -> (later take index, score)."""
    rejected: dict[int, tuple[int, float]] = {}
    for i, t in enumerate(takes):
        if len(t.norm) < 2:
            continue
        best = (-1, 0.0)
        for j in range(i + 1, min(len(takes), i + 1 + s.retake_lookahead)):
            if takes[j].start - t.end > s.retake_window_s:
                break
            score = retake_score(t.norm, takes[j].norm)
            if score > best[1]:
                best = (j, score)
        if best[0] >= 0 and best[1] >= s.retake_similarity:
            rejected[i] = best
    return rejected


def draft(project: Project) -> dict:
    s = settings_for(project)
    fillers = {normalize(f) for f in s.fillers}
    items: list[dict] = []
    rejected: list[dict] = []
    for src in project.sources:
        if src.missing or analysis_error(project, src):
            continue
        a = load_analysis(project, src)
        takes = _takes(a, fillers)
        bad = find_retakes(takes, s)
        for i, (j, score) in bad.items():
            rejected.append(
                {
                    "clip": src.id,
                    "in": round(takes[i].start, 2),
                    "out": round(takes[i].end, 2),
                    "reason": f'earlier take of "{takes[j].text[:50]}" at {takes[j].start:.1f}s '
                    f"(similarity {score:.2f}); the later take is kept",
                }
            )
        kept = [t for i, t in enumerate(takes) if i not in bad]
        clip_items: list[dict] = []
        # Talking blocks: consecutive kept takes with < 2.5 s between them and no rejected take in between.
        block: list[Take] = []

        def flush():
            if block:
                out = block[-1].end + 0.3
                why = 'talking: "' + _snip(join_words(t.text for t in block)) + '"'
                # Keep a reaction (laugh, cheer) that lands right after the last line.
                next_start = next((t.start for t in takes if t.start > block[-1].end), a.duration)
                for s0, s1, _db in a.loud:
                    if block[-1].end - 0.2 <= s0 <= block[-1].end + 2.5 and s1 <= next_start:
                        out = max(out, s1 + 0.3)
                        why += " + reaction"
                        break
                clip_items.append(
                    {
                        "clip": src.id,
                        "in": round(max(0.0, block[0].start - 0.2), 2),
                        "out": round(min(a.duration, out), 2),
                        "why": why,
                    }
                )
                block.clear()

        rejected_spans = [(takes[i].start, takes[i].end) for i in bad]
        for t in kept:
            between_rejected = block and any(block[-1].end <= rs < t.start for rs, _ in rejected_spans)
            if block and (t.start - block[-1].end > 2.5 or between_rejected):
                flush()
            block.append(t)
        flush()

        # B-roll: shots (or parts of shots) without speech; inside each, the best-looking window.
        for cand in candidates(project, src, a):
            shot, f0, f1, length = cand.shot, cand.start, cand.end, cand.length
            if shot.luma < s.dark_luma:
                rejected.append(
                    {
                        "clip": src.id,
                        "in": round(f0, 2),
                        "out": round(f1, 2),
                        "reason": f"very dark shot (brightness {shot.luma:.0f})",
                    }
                )
                continue
            why = f"b-roll ({length:.1f}s shot, {'moving' if shot.motion >= 2 else 'still'})"
            if cand.best is not None:
                start, take = cand.best.start, cand.best.end - cand.best.start
                why += f" · {cand.best.text()}"
            else:  # no picture measurements: as before
                take = min(s.broll_max, length)
                start = f0 + 0.35 * (length - take)  # skip the shaky start of a shot
            clip_items.append({"clip": src.id, "in": round(start, 2), "out": round(start + take, 2), "why": why})
            if length - take > 6:
                rejected.append(
                    {
                        "clip": src.id,
                        "in": round(f0, 2),
                        "out": round(f1, 2),
                        "reason": f"long shot trimmed to {take:.1f}s",
                    }
                )
        clip_items.sort(key=lambda it: it["in"])
        items += _dedupe(clip_items)
    labels = _scene_labels(project, items)
    return {
        "schema": SCHEMA,
        "title": project.name,
        "notes": "Draft made by `roughcut draft` (heuristics only). Edit freely.",
        "captions": "none",
        "items": items,
        "labels": labels,
        "rejected": rejected,
    }


def _scene_labels(project: Project, items: list[dict]) -> list[dict]:
    """With more than one scene: every item is filed under its scene (`section`), and the first
    item of each scene gets a place label that is also a chapter. An unnamed scene shows its
    placeholder ("Scene 3, 35.66N 139.70E"), which is the cue to name it."""
    all_scenes = scenes_for(project)
    if len(all_scenes) < 2:
        return []
    in_scene = scene_of(all_scenes)
    labels: list[dict] = []
    seen: set[int] = set()
    for it in items:
        sc = in_scene.get(it["clip"])
        if sc is None:
            continue
        it["section"] = sc.name
        if sc.number not in seen:
            seen.add(sc.number)
            labels.append(
                {
                    "text": sc.name,
                    "at": {"clip": it["clip"], "t": round(it["in"] + 0.3, 2)},
                    "dur": 2.5,
                    "style": "place",
                    "chapter": True,
                }
            )
    return labels


def _dedupe(items: list[dict]) -> list[dict]:
    """Drop b-roll items that overlap a talking item (talking already shows that picture)."""
    talk = [it for it in items if it["why"].startswith("talking")]
    out = []
    for it in items:
        if not it["why"].startswith("talking") and any(
            min(t["out"], it["out"]) - max(t["in"], it["in"]) > 0.3 for t in talk
        ):
            continue
        out.append(it)
    return out


def _snip(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"
