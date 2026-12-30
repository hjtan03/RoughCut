"""Voiceover: the script, the time each line takes, and how the pictures under it are sized.

`script.md` holds the numbered lines and is the only place their words live, so whatever the user
changes there is what the next build uses. plan.json says which pictures play under which line
(`"vo": 3` on an item) and how a line is used. Until a line is recorded it gets the time it takes to
read at `voiceover_wpm`; the build sizes the pictures to that, and to the real reading later.

Nothing here has a camera timecode: a voiceover is a plain audio file that starts at zero.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import math
import re
import shutil
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import cachefile
from .config import Settings
from .media import probe, run
from .plan import Plan, card_seconds
from .project import Project
from .timebase import fmt_seconds

if TYPE_CHECKING:
    from .build import Timeline

SCRIPT_NAME = "script.md"
RECORDINGS_DIR = "voiceover"  # projects/<name>/voiceover/: the user's recordings; RoughCut only reads it
SCRATCH_DIR = "scratch_voice"  # in the workspace cache: computer readings for the preview
SCRATCH_VERSION = 1

# A blank the writer could not fill from the footage: "[BLANK: what did it cost?]" or "____".
BLANK = re.compile(r"\[BLANK[^\]]*\]|_{3,}", re.IGNORECASE)
_LINE = re.compile(r"^\s{0,3}(\d{1,4})[.)]\s+(\S.*)$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)

HEADER = """# Voiceover script: {name}

<!-- Change the words as much as you like: this file is what gets recorded and what the edit uses.
     Keep each line's number; it ties the line to its pictures. Delete a line to drop it.
     [BLANK: ...] marks something only you know. Fill it in before recording. -->
"""


class ScriptError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class ScriptLine:
    number: int
    text: str
    beat: str = ""  # the heading it stands under

    @property
    def blanks(self) -> list[str]:
        return BLANK.findall(self.text)

    @property
    def spoken(self) -> str:
        """The words to say: the line without its blanks."""
        return " ".join(BLANK.sub(" ", self.text).split())


def script_path(proj: Project) -> Path:
    return proj.root / SCRIPT_NAME


def parse_script(text: str) -> list[ScriptLine]:
    """The numbered lines of a script, in the order written. A line may run on over following
    lines; headings name the beat; comments and anything else are ignored."""
    lines: list[ScriptLine] = []
    errs: list[str] = []
    beat = ""
    open_line = False  # the last numbered line can still be continued
    for raw in _COMMENT.sub("", text).splitlines():
        if not raw.strip():
            open_line = False
            continue
        head = _HEADING.match(raw)
        if head:
            beat, open_line = head[1].strip(), False
            continue
        m = _LINE.match(raw)
        if m:
            number = int(m[1])
            if number < 1:
                errs.append("line numbers start at 1")
            elif any(x.number == number for x in lines):
                errs.append(f"line {number} is there twice: give one of them another number")
            lines.append(ScriptLine(number, " ".join(m[2].split()), beat))
            open_line = True
        elif open_line and not raw.lstrip().startswith(">"):
            lines[-1].text += " " + " ".join(raw.split())
        else:
            open_line = False
    if errs:
        raise ScriptError(errs)
    return lines


def load_script(proj: Project) -> list[ScriptLine] | None:
    f = script_path(proj)
    if not f.is_file():
        return None
    return parse_script(f.read_text(encoding="utf-8", errors="replace"))


def spoken_words(text: str) -> float:
    """How many words a line is when read aloud. A number is more than one word: "¥1,200" is said
    "one thousand two hundred yen"."""
    total = 0.0
    for token in BLANK.sub(" ", text).split():
        digits = sum(ch.isdigit() for ch in token)
        if digits:
            total += 1 + 0.7 * digits
        elif any(ch.isalnum() for ch in token):
            total += 1
    return total


def reserve_seconds(text: str, wpm: float) -> float:
    """The time kept free for a line that is not recorded yet: its words at `wpm`, and a second
    for each blank still to be filled in."""
    blanks = len(BLANK.findall(text))
    return round(max(0.8, spoken_words(text) / wpm * 60.0 + 1.0 * blanks), 3)


# ---------------------------------------------------------------- what the build works with


@dataclass
class VoiceLine:
    """One line as the build sees it: how long it takes and what to do with it."""

    number: int
    text: str
    seconds: float
    use: str = "voice"  # voice | card | skip
    card: str = ""
    gap: float | None = None
    tone: str = ""
    beat: str = ""
    state: str = "reserved"  # reserved (time kept at the reading speed) | recorded
    blanks: list[str] = field(default_factory=list)
    # A recording, once there is one. Times are seconds in that file.
    file: Path | None = None
    file_in: float = 0.0
    gain_db: float = 0.0
    quiet_by: float = 0.0  # dB the voice stays under the dialogue target because its peaks leave no room
    words: list[tuple[float, float, str]] = field(default_factory=list)  # (start, end, word) from the line's start
    match: str = ""  # how well the take fits the line: ok | changed | uncertain
    heard: str = ""  # what the take says
    unrecorded: bool = False  # skipped because a recording was matched and this line is not in it
    problem: str = ""  # something the user has to know about this line


def lines_for(proj: Project, plan: Plan, settings: Settings) -> dict[int, VoiceLine] | None:
    """The voiceover lines of this edit, by number. None when the plan has no voiceover in it."""
    used = plan.voice_lines
    if not used and not plan.voiceover:
        return None
    script = load_script(proj)
    if script is None:
        raise ScriptError(
            [f'plan.json puts pictures under voiceover lines ("vo"), but {proj.name} has no {SCRIPT_NAME}']
        )
    out: dict[int, VoiceLine] = {}
    for ln in script:
        opts = plan.voiceover.get(ln.number)
        use = opts.use if opts else "voice"
        out[ln.number] = VoiceLine(
            number=ln.number,
            text=ln.text,
            seconds=card_seconds(opts.card)
            if opts and use == "card"
            else reserve_seconds(ln.text, settings.voiceover_wpm),
            use=use,
            card=opts.card if opts else "",
            gap=opts.gap if opts else None,
            tone=opts.tone if opts else "",
            beat=ln.beat,
            blanks=ln.blanks,
        )
    from . import recording

    recording.apply(proj, out, settings)
    return out


def spread_words(text: str, seconds: float) -> list[tuple[float, float, str]]:
    """The words of a line spread over its time by their length: where each is said, near enough,
    before there is a recording to say exactly."""
    words = [w for w in BLANK.sub(" ", text).split() if w]
    weights = [max(1, sum(ch.isalnum() for ch in w)) + 1 for w in words]
    total = sum(weights)
    out, t = [], 0.0
    for w, wt in zip(words, weights):
        d = seconds * wt / total
        out.append((round(t, 3), round(t + d, 3), w))
        t += d
    return out


# ---------------------------------------------------------------- sizing the pictures


def _share(amount: int, room: list[int]) -> list[int]:
    """Split `amount` over slots in proportion to their `room`, in whole numbers, no slot over its
    room. `amount` is at most the room there is."""
    total = sum(room)
    if amount <= 0 or total <= 0:
        return [0] * len(room)
    exact = [amount * r / total for r in room]
    out = [min(r, math.floor(x)) for r, x in zip(room, exact)]
    left = amount - sum(out)
    for i in sorted(range(len(room)), key=lambda i: exact[i] - out[i], reverse=True):
        if left <= 0:
            break
        if out[i] < room[i]:
            out[i] += 1
            left -= 1
    for i in range(len(room)):  # rounding can leave a frame or two: wherever there is still room
        take = min(left, room[i] - out[i])
        out[i] += take
        left -= take
    return out


def fit(planned: list[int], least: list[int], grow: list[int], need: int) -> tuple[list[int], int]:
    """New lengths, in frames, for the pictures under one stretch of voiceover that takes `need`.

    `planned` is what the plan asked for, `least` the shortest each may become, `grow` how much
    longer each can get from the footage around it. Returns (frames for each picture, frames still
    missing). A picture given 0 is left out: the voice was too short for all of them, and the last
    ones go first. Frames are missing when every picture is as long as its footage allows."""
    n = len(planned)
    for keep in range(n, 0, -1):
        cur, rest = planned[:keep], [0] * (n - keep)
        total = sum(cur)
        if need >= total:
            extra = need - total
            room = grow[:keep]
            if sum(room) >= extra:
                return [c + g for c, g in zip(cur, _share(extra, room))] + rest, 0
            if keep < n and need > keep:
                # These are too short even at full length, and with one more they were too long to
                # trim politely. Footage beats a gap: keep the one more and trim them all below the
                # usual shortest shot.
                cur, rest = planned[: keep + 1], rest[1:]
                return [c - t for c, t in zip(cur, _share(sum(cur) - need, [c - 1 for c in cur]))] + rest, 0
            return [c + r for c, r in zip(cur, room)] + rest, extra - sum(room)
        slack = [max(0, c - m) for c, m in zip(cur, least[:keep])]
        if sum(slack) >= total - need:
            return [c - t for c, t in zip(cur, _share(total - need, slack))] + rest, 0
    return [max(1, need)] + [0] * (n - 1), 0  # one picture, shorter than a shot should be; the build says so


# ---------------------------------------------------------------- a scratch voice, for the preview only


def speaker() -> str | None:
    """The program that can read a line aloud: macOS `say`, or espeak-ng."""
    return next((t for t in ("say", "espeak-ng") if shutil.which(t)), None)


def scratch_voice(proj: Project, tl: Timeline, wpm: float) -> int:
    """Give every line that has no recording a computer reading, fitted to the time kept for it,
    so the timing can be judged in the preview. Returns how many lines got one.

    The readings live in the workspace cache and are only ever mixed into the preview: the Resolve
    timeline is written from `VoiceCue.file`, which a scratch reading never sets."""
    tool = speaker()
    if tool is None:
        raise ValueError("the scratch voice needs macOS `say` (or espeak-ng), and neither is installed")
    folder = proj.workspace.cache_dir / SCRATCH_DIR
    folder.mkdir(parents=True, exist_ok=True)
    rate = float(tl.rate)
    made = 0
    for cue in tl.voice:
        text = _sayable(cue.text)
        if cue.file is not None or not text:
            continue
        slot = cue.tl_dur / rate
        key = hashlib.sha1(f"{SCRATCH_VERSION}|{tool}|{wpm:g}|{slot:.3f}|{text}".encode()).hexdigest()[:16]
        f = folder / f"{key}.wav"
        if not f.is_file():
            _speak(tool, text, wpm, slot, f)
        cue.scratch = f
        made += 1
    return made


def _sayable(text: str) -> str:
    """A line as a speech program should get it: no blanks, no markdown."""
    return " ".join(re.sub(r"[*_`#]+", "", BLANK.sub(" ", text)).split())


def _speak(tool: str, text: str, wpm: float, slot: float, out: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="roughcut_say_") as tmp:
        words = Path(tmp) / "line.txt"  # from a file: a line may start with a dash
        words.write_text(text + "\n", encoding="utf-8")
        raw = Path(tmp) / ("line.aiff" if tool == "say" else "line.wav")
        if tool == "say":
            run(["say", "-r", str(int(round(wpm))), "-f", str(words), "-o", str(raw)])
        else:
            run(["espeak-ng", "-s", str(int(round(wpm))), "-f", str(words), "-w", str(raw)])
        length = probe(raw).duration
        # A speech program's idea of a reading speed is not exact. Bring the reading to the time kept
        # for the line, within what still sounds like a person; past that it is cut or ends early.
        tempo = min(1.4, max(0.75, length / slot)) if slot > 0 and length > 0 else 1.0
        part = out.with_suffix(".part.wav")
        run(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(raw),
                "-af", f"atempo={tempo:.4f},aresample=48000,atrim=0:{slot:.3f}",
                "-ac", "1", "-c:a", "pcm_s16le", str(part),
            ]
        )  # fmt: skip
        part.replace(out)


# ---------------------------------------------------------------- what the user reads


def stamp(proj: Project) -> str:
    """A short fingerprint of script.md, to tell when a page or a build was made from older words."""
    f = script_path(proj)
    return hashlib.sha1(f.read_bytes()).hexdigest()[:12] if f.is_file() else ""


def total_seconds(lines: Iterable[VoiceLine]) -> float:
    return sum(ln.seconds for ln in lines if ln.use == "voice")


def show(proj: Project, lines: dict[int, VoiceLine], placed: set[int] | None, wpm: float) -> list[str]:
    """The script as a list: each line's number, the time kept for it, and anything to sort out.
    `placed` = the lines some picture is under, or None when there is no plan to say."""
    out: list[str] = []
    beat = None
    for ln in lines.values():
        if ln.beat != beat and ln.beat:
            out += ["", ln.beat]
        beat = ln.beat
        note = []
        if ln.use == "card":
            note.append(f"shown as text: “{ln.card}”")
        elif ln.unrecorded:
            note.append("not recorded: left out")
        elif ln.use == "skip":
            note.append("skipped")
        elif ln.state == "recorded":
            note.append("recorded")
        if placed is not None and ln.number not in placed and ln.use != "skip":
            note.append("no pictures in plan.json")
        if ln.blanks:
            note.append(f"{len(ln.blanks)} blank{'s' if len(ln.blanks) != 1 else ''} to fill in")
        out.append(f"{ln.number:>3}. {ln.seconds:4.1f} s  {ln.text}" + (f"   [{'; '.join(note)}]" if note else ""))
    said = [ln for ln in lines.values() if ln.use == "voice"]
    waiting = [ln for ln in said if ln.state != "recorded"]
    done = [ln for ln in said if ln.state == "recorded"]
    blanks = sum(len(ln.blanks) for ln in waiting)
    foot = []
    if done:  # their time is the reading itself, not an estimate
        foot.append(
            f"{len(done)} line{'s' if len(done) != 1 else ''} recorded · {fmt_seconds(total_seconds(done))} of voice"
        )
    if waiting or not done:
        foot.append(
            f"{len(waiting)} line{'s' if len(waiting) != 1 else ''} to record · "
            f"{fmt_seconds(total_seconds(waiting))} of voice at {wpm:g} words a minute"
            + (f" · {blanks} blank{'s' if blanks != 1 else ''} to fill in" if blanks else "")
        )
    return [*out, "", *foot]


PAGE_NAME = "recording-page.html"

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { font: 17px/1.5 -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1a1a1a; background: #fff;
       max-width: 60rem; margin: 0 auto; padding: 1.5rem; }
h1 { font-size: 1.5rem; margin: 0 0 .2rem; }
.sub { color: #555; margin: 0 0 1rem; }
.how { background: #f4f4f1; border-radius: .5rem; padding: .8rem 1.1rem; margin: 0 0 1.2rem; font-size: .92rem; }
.how li { margin: .15rem 0; }
#plain { position: absolute; opacity: 0; }
.switch { display: inline-block; border: 1px solid #999; border-radius: 2rem; padding: .3rem 1rem; cursor: pointer;
          font-size: .9rem; user-select: none; margin-bottom: 1.2rem; }
.switch .to-pages { display: none; }
#plain:checked ~ .switch .to-plain { display: none; }
#plain:checked ~ .switch .to-pages { display: inline; }
#plain:focus-visible ~ .switch { outline: 2px solid #06c; }
.beat { margin: 1.6rem 0 .4rem; padding-top: .8rem; border-top: 2px solid #1a1a1a; }
.beat h2 { font-size: 1.05rem; margin: 0; }
.beat p { margin: .1rem 0 0; color: #555; font-size: .9rem; }
.line { display: grid; grid-template-columns: 2.6rem 1fr; gap: 0 .6rem; padding: .7rem 0; border-top: 1px solid #ddd;
        break-inside: avoid; }
.n { font-weight: 700; font-size: 1.25rem; text-align: right; font-variant-numeric: tabular-nums; }
.say { font-size: 1.25rem; line-height: 1.45; margin: 0; }
.meta { color: #555; font-size: .85rem; margin: .25rem 0 0; }
.meta b { color: #1a1a1a; }
.tone { font-style: italic; }
.thumbs { display: flex; gap: .4rem; flex-wrap: wrap; margin: 0 0 .45rem; }
.thumbs img { height: 5.2rem; border-radius: .25rem; display: block; }
.blank { background: #ffe58a; border-radius: .2rem; padding: 0 .25rem; }
.off .say { color: #888; text-decoration: line-through; }
.off .n { color: #888; }
#plain:checked ~ main .thumbs, #plain:checked ~ main .meta, #plain:checked ~ main .beat p,
#plain:checked ~ main .off, #plain:checked ~ .how { display: none; }
#plain:checked ~ main .say { font-size: 1.7rem; line-height: 1.6; }
#plain:checked ~ main .n { font-size: 1.7rem; }
#plain:checked ~ main .line { border-top: 0; padding: .9rem 0; }
footer { color: #777; font-size: .8rem; margin-top: 2rem; }
@media print {
  body { max-width: none; padding: 0; font-size: 12pt; }
  .switch { display: none; }
  .thumbs img { height: 3.4rem; }
  .beat { break-after: avoid; }
}
"""


def _esc_line(text: str) -> str:
    """A line as HTML, with its blanks marked."""
    out, pos = [], 0
    for m in BLANK.finditer(text):
        out.append(html.escape(text[pos : m.start()]))
        out.append(f'<span class="blank">{html.escape(m[0])}</span>')
        pos = m.end()
    return "".join(out) + html.escape(text[pos:])


def page(
    title: str,
    name: str,
    lines: dict[int, VoiceLine],
    thumbs: dict[int, list[bytes]],
    beats: dict[str, tuple[int, str]],
    wpm: float,
    script_stamp: str,
    made: str,
) -> str:
    """The recording page: one self-contained HTML file. For every beat, the pictures each line
    plays over, the line, how long it should take and how to say it; and a plain view of only the
    words, to read from while recording. `thumbs` are JPEGs by line; `beats` maps a heading of
    script.md to (number, what the beat is for)."""
    said = [ln for ln in lines.values() if ln.use == "voice"]
    blanks = sum(len(ln.blanks) for ln in said)
    body: list[str] = []
    beat: str | None = None
    for ln in lines.values():
        if ln.beat != beat and ln.beat:
            number, purpose = beats.get(ln.beat, (0, ""))
            head = f"Beat {number} · {html.escape(ln.beat)}" if number else html.escape(ln.beat)
            body.append(
                f'<section class="beat"><h2>{head}</h2>' + (f"<p>{html.escape(purpose)}</p>" if purpose else "")
            )
            body.append("</section>")
        beat = ln.beat
        pics = "".join(
            f'<img alt="" src="data:image/jpeg;base64,{base64.b64encode(j).decode()}">'
            for j in thumbs.get(ln.number, [])
        )
        meta = []
        if ln.use == "voice":
            meta.append(f"<b>{ln.seconds:.0f} s</b>" if ln.seconds >= 10 else f"<b>{ln.seconds:.1f} s</b>")
            if ln.tone:
                meta.append(f'<span class="tone">{html.escape(ln.tone)}</span>')
            if ln.blanks:
                meta.append("fill in the marked blank before recording")
        elif ln.use == "card":
            meta.append(f"not recorded: shown as text, “{html.escape(ln.card)}”")
        else:
            meta.append("not recorded: left out of this edit")
        body.append(
            f'<div class="line{"" if ln.use == "voice" else " off"}" id="line-{ln.number}">'
            f'<div class="n">{ln.number}</div><div>'
            + (f'<div class="thumbs">{pics}</div>' if pics else "")
            + f'<p class="say">{_esc_line(ln.text)}</p><p class="meta">{" · ".join(meta)}</p></div></div>'
        )
    summary = (
        f"{len(said)} line{'s' if len(said) != 1 else ''} · about {fmt_seconds(total_seconds(said))} of voice"
        f" at {wpm:g} words a minute" + (f" · {blanks} blank{'s' if blanks != 1 else ''} to fill in" if blanks else "")
    )
    folder = html.escape(f"projects/{name}/{RECORDINGS_DIR}/")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="roughcut-script" content="{script_stamp}">
<title>{html.escape(title)}: voiceover</title>
<style>{_CSS}</style>
</head>
<body>
<h1>{html.escape(title)}: voiceover</h1>
<p class="sub">{summary}</p>
<input type="checkbox" id="plain">
<label class="switch" for="plain"><span class="to-plain">Show the script only</span><span class="to-pages">Show pictures and notes</span></label>
<ul class="how">
<li>You do not need to say the numbers. Read each line the way you would tell it to a friend; the seconds are a guide, not a limit.</li>
<li>One long take or many files, in any order: both work. If a line goes wrong, say the whole line again; the last complete take is used.</li>
<li>Small changes of wording are fine, and so is a word or two of your own inside a line. A whole new sentence is noted for you to decide on. The pictures are re-timed to how you read, never the other way round.</li>
<li>Put the recording in <code>{folder}</code> when you are done.</li>
<li>To change the words, edit <code>script.md</code> in the project folder: what is written there wins.</li>
</ul>
<main>
{chr(10).join(body)}
</main>
<footer>Made {html.escape(made)} from script.md. If the script has changed since: <code>roughcut voiceover page {html.escape(name)}</code></footer>
</body>
</html>
"""


def page_stamp(path: Path) -> str | None:
    """The fingerprint of the script a recording page was made from; None if there is no page."""
    try:
        m = re.search(r'<meta name="roughcut-script" content="([0-9a-f]*)">', path.read_text(encoding="utf-8")[:2000])
    except OSError:
        return None
    return m[1] if m else ""


def thumbnails(proj: Project, tl: Timeline, per_line: int = 3, width: int = 240) -> dict[int, list[bytes]]:
    """Small pictures of what each line plays over: the middle frame of each shot under it."""
    from concurrent.futures import ThreadPoolExecutor

    from .analyze import SourceCache
    from .media import grab_frames

    wanted: list[tuple[int, Path, float]] = []
    for cue in tl.voice:
        under = [p for p in tl.pieces if p.under_voice and cue.line in p.vo][:per_line]
        for p in under:
            src = SourceCache(proj, p.src).proxy or Path(p.src.path)
            wanted.append((cue.line, src, (p.src_in + p.src_out) / 2))

    def one(job: tuple[int, Path, float]) -> tuple[int, bytes | None]:
        line, src, t = job
        try:
            (img,) = grab_frames(src, [t], width)
        except (OSError, ValueError):
            return line, None  # no ffmpeg, or a file that has gone: the page still has the words
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=72)
        return line, buf.getvalue()

    out: dict[int, list[bytes]] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for line, jpeg in pool.map(one, wanted):
            if jpeg:
                out.setdefault(line, []).append(jpeg)
    return out


def write_page(
    proj: Project, tl: Timeline | None, lines: dict[int, VoiceLine], wpm: float, pictures: bool = True
) -> Path:
    """Write projects/<name>/recording-page.html from the script as it is now."""
    from datetime import datetime

    from . import storyboard

    beats: dict[str, tuple[int, str]] = {}
    try:
        sb = storyboard.load(proj)
    except storyboard.StoryboardError:
        sb = None
    for b in sb.beats if sb else []:
        beats[b.id] = (b.number, b.purpose)
    text = page(
        title=(tl.title if tl else proj.name),
        name=proj.name,
        lines=lines,
        thumbs=thumbnails(proj, tl) if tl is not None and pictures else {},
        beats=beats,
        wpm=wpm,
        script_stamp=stamp(proj),
        made=f"{datetime.now():%Y-%m-%d %H:%M}",
    )
    out = proj.root / PAGE_NAME
    cachefile.write_text(out, text)
    folder = proj.root / RECORDINGS_DIR  # the page says "put your recording here": let it exist
    if not folder.exists() and not folder.is_symlink():
        folder.mkdir(parents=True)
    return out
