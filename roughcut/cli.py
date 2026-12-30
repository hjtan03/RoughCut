"""roughcut command line. Run `roughcut --help`, or `roughcut <command> --help`."""

from __future__ import annotations

import errno
import json
import logging
import re
import sys
import traceback
from pathlib import Path
from typing import NoReturn

import click

from . import __version__, cachefile, runlog
from .config import Workspace, WorkspaceNotFound

log = logging.getLogger("roughcut")


def _ws() -> Workspace:
    try:
        return Workspace.find()
    except WorkspaceNotFound as e:
        raise click.ClickException(str(e)) from e


def _footage_here(proj):
    """For a command that reads the original files: stop with one sentence when their drive or
    folder is away, instead of whatever the command makes of a project with no clips."""
    text = proj.away_error()
    if text:
        raise click.ClickException(text[0].upper() + text[1:] + ".")
    return proj


def _proj(name: str, need_clips: bool = False):
    from .project import Project

    try:
        proj = Project.load(_ws(), name)
    except FileNotFoundError as e:
        raise click.ClickException(str(e)) from e
    ctx = click.get_current_context(silent=True)
    if ctx is not None and ctx.info_name in _LOOKUPS:
        if ctx.obj:
            ctx.obj["project"] = proj  # where a failure is written down
    else:
        _start_log(proj)
    if need_clips and not proj.sources:
        raise click.ClickException(_no_clips(proj))
    return proj


def _no_clips(proj) -> str:
    where = ", ".join(proj.footage) or "its footage folder"
    return (
        f"Project {proj.name} has no clips: no usable video was found in {where}. "
        f"Add video there and run `roughcut new {proj.name} <footage folder>` again."
    )


def _start_log(proj) -> None:
    """Write this run into the project's log folder."""
    ctx = click.get_current_context(silent=True)
    run = ctx.obj.get("run") if ctx is not None and ctx.obj else None
    if ctx is not None and run is not None:
        run.command = ctx.info_name or run.command
        run.open(proj.workspace, runlog.logs_dir(proj.root))


# Commands that only look something up: they get a log file only when they fail.
_LOOKUPS = {"status", "where", "words", "scenes", "mics", "check", "storyboard"}


class _Group(click.Group):
    """Every error is one message that says what to do; the traceback goes to the run's log file, and
    to the terminal with --verbose."""

    def parse_args(self, ctx, args):
        ctx.meta["roughcut.words"] = list(args)
        return super().parse_args(ctx, args)

    def invoke(self, ctx):
        from .analyze import STAGE_SECONDS
        from .build import BuildError
        from .plan import PlanError
        from .storyboard import StoryboardError
        from .voiceover import ScriptError

        ctx.ensure_object(dict)
        STAGE_SECONDS.clear()
        words = ctx.meta["roughcut.words"]
        command = next((w for w in words if not w.startswith("-")), "run")
        run = ctx.obj["run"] = runlog.RunLog(command, words)
        try:
            result = super().invoke(ctx)
        except (click.exceptions.Exit, click.exceptions.Abort, SystemExit) as e:
            # `--help` on a command and Ctrl-C at a prompt are RuntimeErrors too: not errors
            code = getattr(e, "exit_code", getattr(e, "code", 1))
            self._close(run, "done" if not code else f"stopped with exit code {code}")
            raise
        except KeyboardInterrupt:
            self._close(run, "stopped with Ctrl-C")
            raise
        except click.ClickException as e:
            self._close(run, f"failed: {e.message}")
            raise
        except PlanError as e:
            self._fail(ctx, run, e, "plan.json has problems:\n  - " + "\n  - ".join(e.errors))
        except BuildError as e:
            self._fail(ctx, run, e, "cannot build:\n  - " + "\n  - ".join(e.errors))
        except StoryboardError as e:
            self._fail(ctx, run, e, "storyboard.json has problems:\n  - " + "\n  - ".join(e.errors))
        except ScriptError as e:
            self._fail(ctx, run, e, "script.md has problems:\n  - " + "\n  - ".join(e.errors))
        except Exception as e:
            self._fail(ctx, run, e, *_explain(e))
        else:
            self._close(run, "done")
            return result

    @staticmethod
    def _close(run: runlog.RunLog, outcome: str, error: BaseException | None = None) -> None:
        from .analyze import STAGE_SECONDS

        run.close(outcome, error, dict(STAGE_SECONDS))

    def _fail(self, ctx, run: runlog.RunLog, e: Exception, message: str, expected: bool = True) -> NoReturn:
        if run.path is None:  # a lookup, or a command without a project: only a failure is worth a file
            proj = ctx.obj.get("project")
            try:
                ws = proj.workspace if proj else Workspace.find()
                run.open(ws, runlog.logs_dir(proj.root if proj else ws.root))
            except (WorkspaceNotFound, ValueError):
                pass
        if ctx.obj.get("verbose"):
            click.echo("".join(traceback.format_exception(e)).rstrip(), err=True)
        if not expected:
            message += f". Details: {run.where}" if run.path else ". Run it again with `roughcut -v` for the details"
        self._close(run, f"failed: {message}", e)
        raise click.ClickException(message) from e


def _explain(e: Exception) -> tuple[str, bool]:
    """(what to tell the user, does that already say what to do?)"""
    from .analyze import one_line
    from .transcribe import TranscriberUnavailable

    if isinstance(e, OSError) and e.errno is not None:
        if isinstance(e, FileNotFoundError) and str(e.filename) in ("ffmpeg", "ffprobe"):
            return "ffmpeg is not installed. Install it with `brew install ffmpeg`, then run `roughcut doctor`", True
        if e.errno == errno.ENOSPC:
            return "The disk is full. `roughcut clean --cache` shows what the cache holds; then run this again", True
        return f"{e.strerror or type(e).__name__}: {e.filename or 'a file RoughCut uses'}", False
    if isinstance(e, KeyError):
        text = str(e.args[0]) if e.args else ""
        return (text, True) if " " in text else (f"unexpected KeyError: {text}", False)
    if isinstance(e, json.JSONDecodeError):
        return f"a file RoughCut uses is not valid JSON ({one_line(e)})", False
    if isinstance(e, (TranscriberUnavailable, WorkspaceNotFound, FileNotFoundError, ValueError)):
        return str(e), True
    if isinstance(e, RuntimeError):  # mostly ffmpeg and yt-dlp: the reason is the last line they print
        return one_line(e), "`roughcut " in str(e)
    return f"unexpected {type(e).__name__}: {one_line(e)}", False


@click.group(cls=_Group)
@click.version_option(__version__)
@click.option(
    "-v", "--verbose", is_flag=True, help="Show every step, what the libraries say, and the traceback of an error."
)
@click.option("-q", "--quiet", is_flag=True, help="Only results, warnings and errors: no progress lines.")
@click.pass_context
def main(ctx, verbose: bool, quiet: bool) -> None:
    """RoughCut: AI-assisted rough cuts for DaVinci Resolve.

    \b
    Typical flow (Claude Code runs these for you with the roughcut skill):
      roughcut init ~/Vlogs && cd ~/Vlogs
      roughcut style add <youtube link>     # vlogs whose style you love
      roughcut style build
      roughcut new taipei ~/Movies/Taipei   # point at your footage
      roughcut ingest taipei                # transcribe + analyse (cached)
      roughcut pack taipei                  # footage.md + contact sheets to read
      roughcut draft taipei                 # heuristic plan.json to start from
      roughcut build taipei                 # FCPXML + captions + preview + report
    """
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    runlog.setup(verbose, quiet)


# ---------------------------------------------------------------- setup


@main.command()
@click.argument("folder", type=click.Path(file_okay=False, path_type=Path), default=".")
def init(folder: Path) -> None:
    """Create a RoughCut workspace (settings, taste, projects, cache) in FOLDER."""
    ws = Workspace.init(folder)
    click.echo(f"Workspace ready at {ws.root}\nNext: cd {ws.root} && roughcut doctor")


@main.command()
def doctor() -> None:
    """Check what is installed and say what this workspace's settings will really use."""
    from .doctor import run_checks

    ok = run_checks(Workspace.find() if _has_ws() else None)
    if not ok:
        sys.exit(1)


def _has_ws() -> bool:
    try:
        Workspace.find()
        return True
    except WorkspaceNotFound:
        return False


@main.group()
def skill() -> None:
    """Install the Claude Code skill."""


@skill.command("install")
@click.option("--dest", type=click.Path(path_type=Path), default=Path("~/.claude/skills"), show_default=True)
@click.option("--copy", is_flag=True, help="Copy instead of symlinking (symlink keeps it updated with the repo).")
def skill_install(dest: Path, copy: bool) -> None:
    """Make the roughcut skill available to Claude Code."""
    import shutil

    src = Path(__file__).parent / "skill_data" / "roughcut"
    dest = dest.expanduser() / "roughcut"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        dest.unlink()
    elif dest.exists():
        # Only an earlier copy of the skill is replaced. `--dest ~/code` must not delete a git clone
        # that happens to be called RoughCut (and on a Mac, `roughcut` is the same name).
        ours = {p.name for p in src.iterdir()} | {".DS_Store"}
        if not (dest / "SKILL.md").is_file() or {p.name for p in dest.iterdir()} - ours:
            raise click.ClickException(
                f"{dest} already exists and is not an installed skill, so it was left alone. "
                "Move it, or give another --dest (default: ~/.claude/skills)."
            )
        shutil.rmtree(dest)
    if copy:
        shutil.copytree(src, dest)
    else:
        dest.symlink_to(src.resolve(), target_is_directory=True)
    click.echo(f"Installed the roughcut skill at {dest}. Start Claude Code in your workspace and ask it to edit.")


# ---------------------------------------------------------------- projects


@main.command()
@click.argument("name")
@click.argument("footage", nargs=-1, required=True, type=click.Path(path_type=Path))
@click.option(
    "--order",
    type=click.Choice(["capture", "name"]),
    default="capture",
    show_default=True,
    help="Clip order: by capture time (mixes cameras correctly) or by file name.",
)
def new(name: str, footage: tuple[Path, ...], order: str) -> None:
    """Create project NAME from footage files/folders (or add more footage to it)."""
    from .pipeline import new_project

    proj = new_project(_ws(), name, list(footage), order)
    _start_log(proj)
    if not proj.sources:
        raise click.ClickException(_no_clips(proj))
    total = sum(s.info.duration for s in proj.sources)
    from .timebase import fmt_seconds

    click.echo(f"{proj.name}: {len(proj.sources)} clips, {fmt_seconds(total)} of footage")
    for s in proj.sources[:40]:
        click.echo(
            f"  {s.id}  {fmt_seconds(s.info.duration):>8}  {float(s.info.fps):6.3f} fps  "
            f"{s.info.width}x{s.info.height}  {s.name}"
        )
    if len(proj.sources) > 40:
        click.echo(f"  … {len(proj.sources) - 40} more")
    click.echo(f"Next: roughcut ingest {proj.name}")


@main.command()
@click.argument("name")
@click.option("--force", is_flag=True, help="Redo analysis even if cached.")
@click.option("--no-transcribe", is_flag=True, help="Skip speech-to-text (b-roll only).")
@click.option("--no-proxy", is_flag=True, help="Don't make low-res proxies (slower sheets/previews).")
@click.option("--low-disk", is_flag=True, help="Go ahead even if this leaves less free space than min_free_gb.")
def ingest(name: str, force: bool, no_transcribe: bool, no_proxy: bool, low_disk: bool) -> None:
    """Transcribe and analyse every clip (cached per file; re-runs are instant).

    An ingest that writes 1 GB or more says how much first, and stops before it starts if that would
    leave less than min_free_gb (10) GB free."""
    from .pipeline import add_sources
    from .pipeline import ingest as do_ingest

    proj = _proj(name)
    added = add_sources(proj)
    if added:
        click.echo(f"found {len(added)} new clip(s): {', '.join(s.id for s in added)}")
    if not proj.sources:
        raise click.ClickException(_no_clips(proj))
    import time

    from . import analyze, cacheinfo
    from .timebase import fmt_seconds

    settings = proj.workspace.settings
    est = cacheinfo.ingest_size(proj, force=force, proxy=not no_proxy)
    if est.total >= cacheinfo.BIG:
        free = cacheinfo.free_bytes(proj.workspace.cache_dir)
        click.echo(cacheinfo.ingest_notice(est, free, int(settings.proxy_height)))
        stop = cacheinfo.ingest_stop(est, free, float(settings.min_free_gb), proxy=not no_proxy)
        if stop and not (low_disk and free >= est.total):
            raise click.ClickException(stop)
        if stop:
            click.echo(f"going ahead with less than {float(settings.min_free_gb):g} GB left free (--low-disk)")
    t0 = time.perf_counter()
    stats: dict = {}
    failed = do_ingest(proj, force=force, transcribe=not no_transcribe, proxy=not no_proxy, stats=stats)
    for sid, reason in failed.items():
        click.echo(f"skipped {sid} ({proj.source(sid).name}): {reason}")
    done = stats.get("analysed", 0) + stats.get("cached", 0)
    if failed and not done:
        raise click.ClickException(
            f"None of the {len(failed)} clip(s) could be analysed (reasons above). Nothing is ready to pack."
        )
    if failed:
        click.echo(f"{len(failed)} clip(s) could not be analysed and are left out; the rest are ready.")
    took = time.perf_counter() - t0
    work = ", ".join(
        f"{k} {fmt_seconds(v)}" for k, v in sorted(analyze.STAGE_SECONDS.items(), key=lambda kv: -kv[1]) if v >= 0.05
    )
    click.echo(
        f"{stats.get('analysed', 0)} analysed, {stats.get('cached', 0)} already done, in {fmt_seconds(took)}"
        + (f" (work: {work})" if work else "")
    )
    click.echo(f"Done. Next: roughcut pack {name}")


@main.command()
@click.argument("name")
def status(name: str) -> None:
    """Where a project stands: clips, cache, last build, what to review, and what to run next."""
    from .status import lines

    for line in lines(_proj(name)):
        click.echo(line)


@main.command("storyboard")
@click.argument("name")
@click.option("--brief", is_flag=True, help="The list to show the user: no clip ids, no times.")
def storyboard_cmd(name: str, brief: bool) -> None:
    """Check storyboard.json (the first pass: the story, the one question, the beats) and print it as
    a short list to approve."""
    from . import mode as mode_mod
    from . import storyboard as sb_mod

    proj = _proj(name)
    sb = sb_mod.load(proj)
    if sb is None:
        raise click.ClickException(
            f"{proj.name} has no storyboard.json yet. It is written after reading footage.md: the story, the "
            "one question the video answers, and the beats."
        )
    mode = mode_mod.read(proj)
    for line in sb_mod.brief(sb, mode) if brief else sb_mod.lines(sb, proj, mode):
        click.echo(line)
    if brief:
        return
    if mode is None:
        click.echo(f"Next: roughcut mode {proj.name} voiceover   (or: no-voiceover)")


@main.command("mode")
@click.argument("name")
@click.argument("mode", required=False, type=click.Choice(["voiceover", "no-voiceover"]))
def mode_cmd(name: str, mode: str | None) -> None:
    """Show or choose how a project is edited: with your voiceover, or without.

    Each mode has its own plan. Switching parks plan.json in plans/ and brings the other mode's plan
    back; the storyboard, the script and your recordings stay as they are."""
    from . import mode as mode_mod

    proj = _proj(name)
    if mode is None:
        now = mode_mod.read(proj)
        click.echo(f"{proj.name}: {now + ' mode' if now else 'no mode chosen yet'}")
        for m in mode_mod.MODES:
            here = proj.plan_file.is_file() and m == now
            kept = mode_mod.parked(proj, m).is_file()
            click.echo(f"  {m}: {'plan.json' if here else f'plans/{m}.json' if kept else 'no plan yet'}")
        return
    for line in mode_mod.switch(proj, mode):
        click.echo(line)


@main.command()
@click.argument("name")
@click.argument("clip", required=False)
@click.argument("span", required=False, metavar="[FROM-TO]")
@click.option("--find", "text", help='Find where something is said, e.g. --find "best tofu ever".')
def words(name: str, clip: str | None, span: str | None, text: str | None) -> None:
    """Word-by-word times, for a cut inside a sentence.

    With CLIP: every word with the `in` and `out` to put in plan.json; FROM-TO (8-17, 1:02-1:10)
    limits it to a part of the clip. With --find: the plan item for exactly those words, in CLIP or
    in every clip, and what a build makes of it."""
    from . import words as words_mod

    if not clip and not text:
        raise click.UsageError("Say which clip (C001), or what to look for with --find.")
    if span and text:
        raise click.UsageError("Use either a FROM-TO range or --find, not both.")
    proj = _proj(name, need_clips=True)
    sources = [proj.source(clip)] if clip else proj.sources
    if text:
        lines = words_mod.find_lines(proj, sources, text)
    else:
        lines = words_mod.table(proj, sources[0], words_mod.parse_range(span) if span else None)
    for line in lines:
        click.echo(line)


@main.command()
@click.argument("name")
@click.option("--every", type=float, default=4.0, show_default=True, help="Seconds between sheet frames in long shots.")
@click.option("--no-sheets", is_flag=True)
def pack(name: str, every: float, no_sheets: bool) -> None:
    """Write analysis/footage.md (transcripts, cuts, pauses) and contact sheets."""
    from .pack import pack as do_pack

    proj = _proj(name, need_clips=True)
    from . import storyboard as sb_mod
    from .scenes import scenes_for

    p = do_pack(proj, every=every, sheets=not no_sheets)
    n = len(list((proj.analysis_dir / "sheets").glob("*.jpg")))
    made = f"and {n} contact sheets" if not no_sheets else "(the contact sheets are left as they were)"
    click.echo(f"wrote {p.relative_to(proj.workspace.root)} {made}")
    unnamed = sum(1 for s in scenes_for(proj) if not s.given_name)
    if unnamed:
        click.echo(f"Next: read it, then name the scenes: roughcut scenes {name}")
    elif not sb_mod.path(proj).is_file() and not proj.plan_file.is_file():
        click.echo(f"Next: the first pass. Write storyboard.json, then: roughcut storyboard {name}")


@main.command()
@click.argument("name")
@click.option("--force", is_flag=True, help="Overwrite an existing plan.json.")
@click.option("--out", type=click.Path(path_type=Path), help="Write somewhere other than plan.json.")
def draft(name: str, force: bool, out: Path | None) -> None:
    """Heuristic first plan: all talking (retakes dropped, pauses tightened) + trimmed b-roll."""
    from .draft import draft as do_draft

    proj = _proj(name, need_clips=True)
    target = out or proj.plan_file
    if target.exists() and not force:
        raise click.ClickException(f"{target} exists; use --force or --out")
    plan = do_draft(proj)
    target.write_text(json.dumps(plan, indent=1, ensure_ascii=False))
    click.echo(f"wrote {target} ({len(plan['items'])} items, {len(plan['rejected'])} rejected)")


def _no_plan(proj) -> str:
    """One line for a project with no plan.json: what to write it from."""
    from . import mode as mode_mod
    from . import storyboard as sb_mod

    how = mode_mod.read(proj)
    if how:
        other = next(m for m in mode_mod.MODES if m != how)
        kept = f" (the {other} plan, with its times and cuts, is in plans/{other}.json)"
        return f"{proj.name} has no {how} plan yet: write plan.json from storyboard.json" + (
            kept if mode_mod.parked(proj, other).is_file() else ""
        )
    if sb_mod.path(proj).is_file():
        return f"{proj.name} has no plan.json yet. Choose the mode first: roughcut mode {proj.name} voiceover   (or: no-voiceover)"
    return f"{proj.name} has no plan.json yet. Write storyboard.json first, or: roughcut draft {proj.name}"


@main.command()
@click.argument("name")
@click.option("--plan", "plan_path", type=click.Path(exists=True, path_type=Path))
def check(name: str, plan_path: Path | None) -> None:
    """Validate plan.json and show length, warnings and the style check (fast, writes nothing)."""
    from .metrics import compare
    from .pipeline import check as do_check
    from .timebase import fmt_seconds

    proj = _proj(name, need_clips=True)
    if plan_path is None and not proj.plan_file.is_file():
        raise click.ClickException(_no_plan(proj))
    tl, metrics, eff = do_check(proj, plan_path)
    click.echo(
        f"OK: {fmt_seconds(tl.duration)}, {len(tl.pieces)} shots, {len(tl.overlays)} labels, "
        f"{len(tl.captions)} caption lines, {len(tl.markers)} markers"
    )
    from . import storyboard as sb_mod

    try:
        sb = sb_mod.load(proj)
    except sb_mod.StoryboardError:
        sb = None  # its problems are among the warnings below
    from . import mode as mode_mod
    from .resolve import is_standing

    for line in sb_mod.length_lines(tl, sb.target if sb else None):
        click.echo(line)
    if sb is not None:
        for line in sb_mod.cover_lines(sb, [el.section for el in tl.elements], mode_mod.read(proj)):
            click.echo(line)
    for w in tl.warnings:
        click.echo(f"  {'·' if is_standing(w) else '!'} {w}")
    rows = compare(metrics, eff["targets"], eff.get("ranges"))
    from .metrics import audio_notes, unchecked_lines

    left_out = unchecked_lines(eff.get("unchecked", {}))
    if rows or left_out:
        click.echo("style check (this edit vs your taste):")
        for label, ours, target, verdict in rows:
            click.echo(
                f"  {'✓' if verdict == 'ok' else '·'} {label}: {ours} vs {target}"
                f"{'' if verdict == 'ok' else f' ({verdict})'}"
            )
        for line in left_out:
            click.echo(f"  – {line}")

    for note in audio_notes(eff["targets"]):
        click.echo(f"  ♪ {note}")


@main.command()
@click.argument("name")
@click.option("--plan", "plan_path", type=click.Path(exists=True, path_type=Path))
@click.option("--preview/--no-preview", default=None, help="Render a low-res preview of the edit.")
@click.option("--reel/--no-reel", default=None, help="Render the reel of everything left out.")
@click.option("--version", "version", help="Output folder name (default: next v1, v2, …; never overwrites).")
@click.option(
    "--scratch-voice",
    is_flag=True,
    help="Read the voiceover lines that are not recorded yet with a computer voice, in the preview only, "
    "to judge the timing. It is never in the Resolve timeline.",
)
def build(name: str, plan_path: Path | None, preview, reel, version, scratch_voice: bool) -> None:
    """Build the Resolve timeline (FCPXML), captions, labels, preview and report."""
    from .pipeline import build as do_build

    proj = _proj(name, need_clips=True)
    outputs = do_build(proj, plan_path, preview=preview, reel=reel, version=version, scratch_voice=scratch_voice)
    fcp = outputs["fcpxml"]
    assert fcp is not None  # build always writes it
    folder = fcp.parent
    click.echo(f"built {folder.relative_to(proj.workspace.root)}/")
    for kind, p in outputs.items():
        if p and kind != "page":
            click.echo(f"  {p.name}")
    page = outputs.get("page")
    if page:
        click.echo(f"recording page: {page.relative_to(proj.workspace.root)}")
    same = _same_cut_as(folder)
    if same:
        click.echo(
            f"same cut as {same}: every shot is where it was. Only labels, captions, markers or sound "
            "can differ, so the cut sheets need no second look."
        )


def _same_cut_as(folder: Path) -> str:
    """The name of the version before `folder` when both have exactly the same pictures at the same
    times; "" otherwise."""
    from . import cachefile

    def number(p: Path) -> int:
        return int(p.name[1:]) if p.name[1:].isdigit() and p.name.startswith("v") else -1

    def cut(p: Path):
        data = cachefile.read_json(p / "timeline.json")
        return data.get("elements") if isinstance(data, dict) else None

    older = [p for p in folder.parent.iterdir() if p.is_dir() and 0 <= number(p) < number(folder)]
    if not older:
        return ""
    before = max(older, key=number)
    now = cut(folder)
    return before.name if now and now == cut(before) else ""


@main.group("voiceover")
def voiceover_group() -> None:
    """The voiceover of a project: its script (script.md), the page to record from, and matching
    your recording to the lines."""


def _voice_lines(proj):
    """(lines by number, the lines that have pictures or None without a plan, the checked timeline or None)."""
    from . import taste
    from . import voiceover as vo
    from .pipeline import check
    from .plan import Plan

    settings = taste.settings_for(proj)
    if proj.plan_file.is_file():
        plan = Plan.load(proj.plan_file)
        lines = vo.lines_for(proj, plan, settings)
        if lines is not None:
            tl = check(proj)[0] if plan.voice_lines else None
            return lines, set(plan.voice_lines), tl
    script = vo.load_script(proj)
    if script is None:
        raise click.ClickException(
            f"{proj.name} has no script.md yet. It is written in voiceover mode, after the storyboard: "
            "numbered lines, one idea each."
        )
    lines = {
        ln.number: vo.VoiceLine(
            ln.number, ln.text, vo.reserve_seconds(ln.text, settings.voiceover_wpm), beat=ln.beat, blanks=ln.blanks
        )
        for ln in script
    }
    return lines, None, None


@voiceover_group.command("show")
@click.argument("name")
def voiceover_show(name: str) -> None:
    """List the lines of script.md: each one's number, the time kept for it, and what is still to sort
    out (a blank to fill in, a line with no pictures)."""
    from . import voiceover as vo

    proj = _proj(name)
    lines, placed, _tl = _voice_lines(proj)
    for line in vo.show(proj, lines, placed, proj.workspace.settings.voiceover_wpm):
        click.echo(line)


@voiceover_group.command("page")
@click.argument("name")
def voiceover_page(name: str) -> None:
    """Write recording-page.html in the project folder: for each beat the pictures, the numbered
    line, its target seconds and a note on tone, with a script-only view to read from. Self-contained,
    printable. Run it again after changing script.md."""
    from . import voiceover as vo

    proj = _proj(name)
    lines, _placed, tl = _voice_lines(proj)
    out = vo.write_page(proj, tl, lines, proj.workspace.settings.voiceover_wpm)
    click.echo(f"wrote {out.relative_to(proj.workspace.root)}")
    if tl is None:
        click.echo("  (no pictures on it yet: plan.json does not put any under the lines)")


@voiceover_group.command("match")
@click.argument("name")
@click.option("--again", is_flag=True, help="Listen to every recording again instead of using what was heard before.")
def voiceover_match(name: str, again: bool) -> None:
    """Listen to the recordings in the project's voiceover/ folder and find each line of script.md
    in them: one long take or many files, in any order, with retakes. The last complete take of each
    line is used. Lists the lines that are missing, uncertain or worded differently, and what was
    said but not used. Writes takes.json; the next build re-times the pictures to your reading."""
    from . import recording, taste
    from . import voiceover as vo

    proj = _proj(name)
    script = vo.load_script(proj)
    if script is None:
        raise click.ClickException(f"{proj.name} has no script.md to match a recording to.")
    where = recording.folder(proj).relative_to(proj.workspace.root)
    if not recording.files(proj):
        raise click.ClickException(
            f"There is no recording in {where}/ yet. Put your audio there (wav, m4a, mp3, aiff, flac…): one long "
            "take or many files."
        )
    takes = recording.run(proj, script, taste.settings_for(proj), force=again)
    for line in recording.summary(script, takes, proj.workspace.settings.voiceover_wpm):
        click.echo(line)
    click.echo("")
    click.echo(f"wrote {recording.takes_path(proj).relative_to(proj.workspace.root)}")
    if any(row.get("state") != "missing" for row in takes["lines"].values()):
        click.echo(f"Next: roughcut build {proj.name}   (re-times the pictures to your reading, as a new version)")
        if proj.out_dir.is_dir() and any(proj.out_dir.glob("v*/timeline.json")):
            click.echo("  ! A new version is a new timeline: changes made in Resolve to an earlier one are not in it.")
    else:
        click.echo("No line of the script was found in the recording. Is it the right file, and the right script?")


@main.command("eval")
@click.argument("name")
@click.argument("labels", type=click.Path(exists=True, path_type=Path))
@click.option("--accept", is_flag=True, help="Store this result as the baseline later runs are compared with.")
def eval_cmd(name: str, labels: Path, accept: bool) -> None:
    """Score tightening against markers you placed by ear (um / dead / cut / keep) in an FCPXML
    exported from Resolve. Fails if the result is worse than the stored baseline."""
    from . import evaluate

    proj = _proj(name)
    r = evaluate.run(proj, labels, accept=accept)
    lab, status = r["labels"], r["status"]
    clips = len({x.clip for x in lab.labels})
    click.echo(
        f"{len(lab.labels)} labels on {clips} clip{'s' if clips != 1 else ''}"
        + (f"; {len(lab.ignored)} other markers ignored" if lab.ignored else "")
    )
    if lab.unmatched:
        click.echo(f"  ! not in this project, skipped: {', '.join(lab.unmatched)}")
    compared = status in ("regression", "better", "same")
    for line in evaluate.summary_lines(r["result"], r["baseline"] if compared else None):
        click.echo(line)
    click.echo(f"details: {r['dir'] / 'report.md'}")
    if status == "first":
        click.echo("Stored as the baseline. Later runs are compared with it.")
    elif status == "same":
        click.echo("Same as the baseline.")
    elif status == "better":
        click.echo("BETTER than the baseline:")
        for line in r["better"]:
            click.echo(f"  + {line}")
        click.echo("Stored as the new baseline." if accept else "Run again with --accept to make this the baseline.")
    elif status == "labels-changed":
        if accept:
            click.echo("The labels file changed; this result is the new baseline.")
        else:
            click.echo(
                "The labels file has changed since the baseline was stored, so the two cannot be compared.\n"
                "Run again with --accept to make this result the baseline.",
                err=True,
            )
            raise SystemExit(1)
    else:
        click.echo("", err=True)
        click.echo(
            f"REGRESSION: {len(r['worse'])} thing{'s' if len(r['worse']) != 1 else ''} got worse than the baseline:",
            err=True,
        )
        for line in r["worse"]:
            click.echo(f"  - {line}", err=True)
        for line in r["better"]:
            click.echo(f"  + {line}", err=True)
        if accept:
            click.echo("Stored as the new baseline anyway (--accept).", err=True)
        else:
            click.echo("The baseline was not changed. If this is intended, run again with --accept.", err=True)
            raise SystemExit(1)


@main.command()
@click.argument("name")
@click.option("--count", type=click.IntRange(1, 50), default=10, show_default=True, help="How many of each.")
def broll(name: str, count: int) -> None:
    """Rank every b-roll candidate by picture quality and make a sheet of the best and worst picks."""
    from .broll import picks_sheet, too_dark

    proj = _footage_here(_proj(name))
    path, top, bottom = picks_sheet(proj, count)
    for title, rows in (("best", top), ("worst", bottom)):
        if rows:
            click.echo(f"{title}:")
        for c in rows:
            click.echo(f"  {c.clip} {c.pick.start:7.1f}–{c.pick.end:<7.1f} {c.pick.text()}")
    dark = too_dark(proj)
    if dark:
        click.echo(
            f"not ranked: {dark} stretch{'es' if dark != 1 else ''} too dark to use "
            '(listed as "dark shots" in footage.md)'
        )
    click.echo(f"wrote {path.relative_to(proj.workspace.root)}")


@main.command()
@click.argument("name")
@click.option(
    "--name",
    "rename",
    nargs=2,
    metavar="N TEXT",
    help='Name scene N, e.g. --name 3 "Shibuya crossing". An empty TEXT removes the name.',
)
def scenes(name: str, rename: tuple[str, str] | None) -> None:
    """List the project's scenes (clips shot in one place at one time), or name one."""
    from . import scenes as sc_mod

    proj = _proj(name)
    found = sc_mod.scenes_for(proj)
    if rename:
        number, text = rename
        match = [sc for sc in found if str(sc.number) == number.strip()]
        if not match:
            raise click.ClickException(
                f"There is no scene {number}. {proj.name} has scenes 1 to {len(found)}."
                if found
                else f"{proj.name} has no scenes (no clips)."
            )
        sc_mod.save_name(proj, match[0], text)
        found = sc_mod.scenes_for(proj)
        click.echo(f"scene {number} is now: {match[0].placeholder if not text.strip() else text.strip()}")
    for line in sc_mod.lines(found):
        click.echo(line)
    if not found:
        click.echo("no clips, so no scenes")


@main.command()
@click.argument("name")
def mics(name: str) -> None:
    """Show the separate audio files (an external mic's recording) and the clips they line up with."""
    from . import micsync

    proj = _proj(name)
    rows = micsync.report(proj)
    if not rows:
        click.echo("no audio files in the footage folder")
        return
    for line in rows:
        click.echo(line)
    for src in proj.sources:
        text = micsync.describe(micsync.load_link(proj, src))
        if text:
            click.echo(f"{src.id}: {text}")


@main.command()
@click.argument("name")
@click.argument("time")
@click.option("--version")
def where(name: str, time: str, version: str | None) -> None:
    """Map a time in the edit (e.g. 3:12 or 00:03:12:05) to its plan item, source clip and words."""
    from .pipeline import where as do_where

    click.echo(do_where(_proj(name), time, version))


@main.command()
@click.argument("name")
@click.option(
    "--at",
    help="These edit times instead of every cut, comma-separated: 47, 0:47 or a Resolve "
    "timecode, as `roughcut where` takes them. Written as qa/at_NN.jpg.",
)
@click.option("--labels", is_flag=True, help="The middle of every label instead of every cut (qa/labels_NN.jpg).")
@click.option("--big", is_flag=True, help="Frames three times the size, two across: to read a small label.")
@click.option("--version")
def frames(name: str, at: str | None, labels: bool, big: bool, version: str | None) -> None:
    """Contact sheets of the frames around every cut (from the preview), for checking by eye."""
    from .pipeline import cut_frames

    if at and labels:
        raise click.UsageError("use --at or --labels, not both")
    times = [x.strip() for x in at.split(",") if x.strip()] if at else None
    for p in cut_frames(_proj(name), version, times, width=960 if big else 320, labels=labels):
        click.echo(p)


@main.command()
@click.argument("footage", nargs=-1, type=click.Path(exists=True, path_type=Path))
@click.option("--project", "from_project", help="Take the clip from this project instead of a path.")
def selftest(footage: tuple[Path, ...], from_project: str | None) -> None:
    """Build a tiny timeline for checking a Resolve import: cuts at known frames, a punch-in, a muted
    piece, a black gap, a label and a marker, with a checklist of what to see at each timecode.

    FOOTAGE is a clip or a folder (the clip with embedded timecode / 59.94 fps is preferred)."""
    from .selftest import run_selftest

    if not footage and not from_project:
        raise click.ClickException("give a clip or folder, or --project NAME")
    ws = _ws()
    outputs = run_selftest(ws, list(footage), from_project)
    fcp = outputs["fcpxml"]
    assert fcp is not None  # build always writes it
    folder = fcp.parent
    click.echo(f"built {folder.relative_to(ws.root)}/")
    click.echo(f"  import {fcp.name} into Resolve, then follow report.md (about two minutes)")


@main.command()
@click.option(
    "--all",
    "everything",
    is_flag=True,
    help="Also delete analysis of files no project uses any more (re-ingest needed to get it back).",
)
@click.option("--cache", "show", is_flag=True, help="Only show what the cache holds and how big it is; delete nothing.")
def clean(everything: bool, show: bool) -> None:
    """Free disk space: preview/reel render caches (and with --all, unused analysis)."""
    import shutil

    from . import micsync
    from .project import Project

    ws = _ws()
    if show:
        from . import cacheinfo

        for line in cacheinfo.lines(cacheinfo.report(ws)):
            click.echo(line)
        return
    freed = 0

    def rm(p: Path) -> None:
        nonlocal freed
        if p.is_dir() and not p.is_symlink():
            freed += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            shutil.rmtree(p)

    if everything:
        # What clips are in use must be known before anything goes: an unreadable project stops here.
        projects = [Project.read(ws, f) for f in ws.project_files()]
    rm(ws.cache_dir / "preview_segments")
    rm(ws.cache_dir / "reel_segments")
    if everything:
        used = set()
        for proj in projects:
            used |= {s.key for s in proj.sources} | micsync.cache_names(proj)
        for d in ws.cache_dir.iterdir() if ws.cache_dir.is_dir() else []:
            # Only folders named the way RoughCut names them: .cache may be a link to a shared disk.
            if re.fullmatch(r"(mic-)?[0-9a-f]{16}", d.name) and d.name not in used:
                rm(d)
    click.echo(f"freed {freed / 1e9:.2f} GB")


@main.command()
@click.argument("folder", type=click.Path(exists=True, path_type=Path))
@click.option("--name", default=None, help="Project name (default: folder name).")
@click.option("--no-transcribe", is_flag=True)
@click.option("--force", is_flag=True, help="Replace the project's plan.json if it already has one.")
def process(folder: Path, name: str | None, no_transcribe: bool, force: bool) -> None:
    """One shot, no AI: new + ingest + draft + build. Run inside a workspace."""
    from .draft import draft as do_draft
    from .pipeline import build as do_build
    from .pipeline import ingest as do_ingest
    from .pipeline import new_project

    ws = _ws()
    pname = name or folder.resolve().name.replace(" ", "-").lower()
    plan_file = ws.project_dir(pname) / "plan.json"
    if plan_file.exists() and not force:
        raise click.ClickException(
            f"project {pname} already has a plan.json, which this would replace. Run `roughcut build {pname}` "
            "to build it, or add --force to draft a new one."
        )
    proj = new_project(ws, pname, [folder])
    _start_log(proj)
    stats: dict = {}
    failed = do_ingest(proj, transcribe=not no_transcribe, stats=stats)
    for sid, reason in failed.items():
        click.echo(f"skipped {sid} ({proj.source(sid).name}): {reason}")
    if failed and not stats:
        raise click.ClickException(f"None of the {len(failed)} clip(s) could be analysed (reasons above).")
    cachefile.write_text(proj.plan_file, json.dumps(do_draft(proj), indent=1, ensure_ascii=False))
    outputs = do_build(proj)
    click.echo(f"done: {outputs['fcpxml']}")


# ---------------------------------------------------------------- style / taste


@main.group()
def style() -> None:
    """Learn a style from reference vlogs."""


@style.command("add")
@click.argument("source")
@click.option("--name", help="Short name for this reference.")
@click.option("--weight", type=float, default=1.0, show_default=True, help="How much it counts in the blend.")
def style_add(source: str, name: str | None, weight: float) -> None:
    """Analyse a YouTube link or a video file you like the style of."""
    from .style import add_reference

    ws = _ws()
    d = add_reference(ws, source, name, weight)
    m = json.loads((d / "metrics.json").read_text())["metrics"]
    click.echo(f"added {d.name}: " + ", ".join(f"{k}={v}" for k, v in m.items()))
    from .style import list_refs

    if next((r["notes_filled"] for r in list_refs(ws) if r["dir"] == d), False):
        click.echo("Its notes are kept as they are. Next: `roughcut style build`.")
    else:
        click.echo(
            f"Next: read {d.relative_to(ws.root)}/sheets/*.jpg and fill in notes.md, then `roughcut style build`."
        )


@style.command("list")
def style_list() -> None:
    """List references and their key metrics."""
    from .style import list_refs

    refs = list_refs(_ws())
    if not refs:
        click.echo("no references yet: roughcut style add <youtube link>")
    for r in refs:
        m = r["metrics"]
        click.echo(
            f"{r['slug']}  (weight {r['meta'].get('weight', 1.0)})  median shot {m.get('pacing.median_shot')}s, "
            f"{m.get('pacing.cuts_per_min')} cuts/min, punch-ins {m.get('punch.per_min')}/min, "
            f"speech {m.get('speech.share')}%  notes: {'filled' if r['notes_filled'] else 'EMPTY'}"
        )
        body = m.get("pacing.body_cuts_per_min")
        quiet = m.get("speech.longest_quiet")
        click.echo(
            f"    opening {m.get('pacing.opening_cuts_per_min', '?')} cuts/min (first 2 min), "
            f"body {'none: too short' if body is None else f'{body} cuts/min'}, "
            f"longest stretch without talking {'not measured (no captions)' if quiet is None else f'{quiet:g} s'}"
        )


@style.command("rm")
@click.argument("slug")
def style_rm(slug: str) -> None:
    """Remove a reference."""
    import shutil

    from .style import ref_dir

    shutil.rmtree(ref_dir(_ws(), slug))
    click.echo(f"removed {slug}; run `roughcut style build` to update the profile")


@style.command("weight")
@click.argument("slug")
@click.argument("weight", type=float)
def style_weight(slug: str, weight: float) -> None:
    """Change how much a reference counts in the blend."""
    from .style import ref_dir

    f = ref_dir(_ws(), slug) / "meta.json"
    meta = json.loads(f.read_text())
    meta["weight"] = weight
    f.write_text(json.dumps(meta, indent=1))
    click.echo(f"{slug} weight = {weight}; run `roughcut style build`")


@style.command("build")
def style_build() -> None:
    """Blend all references into taste/profile.json (targets for the style check)."""
    from .style import build_profile

    prof = build_profile(_ws())
    click.echo(f"profile from {len(prof['references'])} reference(s):")
    for k, v in prof["targets"].items():
        lo, hi = prof["range"][k]
        click.echo(f"  {k} = {v}   (refs {lo}–{hi})")
    for k, slugs in prof.get("left_out", {}).items():
        click.echo(
            f"{k}: from the references with captions only. Left out of this one number, kept for the rest: "
            f"{', '.join(slugs)} (no captions, so their talking was read from the sound, where music counts as talking)"
        )


@main.group()
def taste() -> None:
    """Your editing rules and label styles."""


@taste.command("show")
@click.option("--json", "as_json", is_flag=True)
def taste_show(as_json: bool) -> None:
    """Effective targets (references + rules), every active rule, label styles."""
    from . import taste as t

    ws = _ws()
    eff = t.effective(ws)
    data = t.load(ws)
    if as_json:
        click.echo(
            json.dumps(
                {"effective": eff, "rules": t.active_rules(data), "label_styles": data.get("label_styles", {})},
                indent=1,
                ensure_ascii=False,
            )
        )
        return
    if not eff["targets"] and not t.active_rules(data) and not data.get("label_styles"):
        click.echo("No taste yet: nothing learned from references, no rules. Edit by the craft defaults.")
        return
    click.echo("targets:")
    scoped = {r["key"]: t.scope(r) for r in t.active_rules(data) if r.get("key")}
    for k, v in sorted(eff["targets"].items()):
        shown = scoped[k] if eff["origin"].get(k, "").startswith("rule") and k in scoped else v
        click.echo(f"  {k} = {shown}   ({eff['origin'].get(k)})")
    click.echo("rules:")
    for r in t.active_rules(data):
        key = f"  [{r['key']}={t.scope(r)}]" if r.get("key") else ""
        click.echo(f"  {r['id']} ({r['source']}, {r['added']}): {r['text']}{key}")
    styles = data.get("label_styles", {})
    if styles:
        click.echo("label styles: " + ", ".join(styles))
    refs = eff.get("references", [])
    if refs:
        click.echo("reference notes (read these before editing): " + ", ".join(r["notes"] for r in refs))


@taste.command("add")
@click.argument("text")
@click.option("--key", help="Optional measurable key this rule sets (see `roughcut taste keys`).")
@click.option("--value", help="Value for --key (number, true/false, or text).")
@click.option(
    "--range",
    "span",
    nargs=2,
    type=float,
    help="Instead of --value, for something an edit is measured on: the lowest and highest that are fine.",
)
@click.option(
    "--only",
    type=click.Choice(["voiceover", "no-voiceover"]),
    help="The rule is for edits made this way; the others are not checked against its key.",
)
@click.option("--source", default="user", show_default=True, help="user | claude | ref:<slug>")
@click.option("--replaces", multiple=True, help="Rule id(s) this one replaces.")
def taste_add(
    text: str,
    key: str | None,
    value: str | None,
    span: tuple[float, float] | None,
    only: str | None,
    source: str,
    replaces: tuple[str, ...],
) -> None:
    """Add a rule, e.g. roughcut taste add "keep captions lowercase" --key captions.case --value lower

    A range, for voiceover edits only:
    roughcut taste add "talking 70 to 80 percent" --key speech.share --range 70 80 --only voiceover"""
    from . import taste as t

    try:
        rule = t.add_rule(_ws(), text, key, _parse_value(value), source, list(replaces), span or None, only)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"added {rule['id']}" + (f": {key} = {t.scope(rule)}" if key else ""))


def _parse_value(v: str | None):
    if v is None:
        return None
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v) if v.lstrip("-").isdigit() else float(v)
    except ValueError:
        return v


@taste.command("rm")
@click.argument("rule_id")
def taste_rm(rule_id: str) -> None:
    """Delete a rule."""
    from . import taste as t

    t.remove_rule(_ws(), rule_id)
    click.echo(f"removed {rule_id}")


@taste.command("keys")
def taste_keys() -> None:
    """Keys a rule can set."""
    from .metrics import METRICS
    from .taste import EXTRA_KEYS

    for k, (label, unit) in METRICS.items():
        click.echo(f"  {k:28} {label} ({unit})")
    for k, desc in EXTRA_KEYS.items():
        click.echo(f"  {k:28} {desc}")


@taste.command("style")
@click.argument("name")
@click.argument("style_json")
def taste_style(name: str, style_json: str) -> None:
    """Save a label style, e.g. roughcut taste style place '{"font": "Playfair Display Italic", "size": 0.05}'"""
    from . import taste as t

    try:
        st = json.loads(style_json)
    except json.JSONDecodeError as e:
        raise click.ClickException(f"not JSON: {e}") from e
    t.set_style(_ws(), name, st)
    click.echo(f"saved label style {name!r}")


@taste.command("lint")
def taste_lint() -> None:
    """Find conflicting or stale rules, empty reference notes, an outdated profile."""
    from . import taste as t

    issues = t.lint(_ws())
    if not issues:
        click.echo("taste is consistent")
        return
    for i in issues:
        click.echo(f"  ! {i}")
    sys.exit(1)


if __name__ == "__main__":
    main()
