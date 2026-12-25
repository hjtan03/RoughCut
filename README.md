# RoughCut

AI-assisted rough cuts of travel vlogs, delivered as a DaVinci Resolve timeline you keep editing.

**Claude Code makes the editorial decisions. RoughCut does everything that has to be exact.**
Claude reads your footage as transcripts and contact sheets, asks what the episode is about,
proposes a storyboard, and writes an edit plan. RoughCut turns that plan into a frame-accurate
FCPXML timeline for Resolve (free or Studio). Every cut stays on your original files, labels are
clips on V2 you can move, and captions are a subtitle track. Nothing is baked in.

Your taste comes from vlogs you love: give it YouTube links and it measures their pacing, punch-ins,
black beats, loudness and how much is talking vs music, and Claude studies their contact sheets for
typography, captions and graphics. The edit is then checked against that blended profile.

```
footage folder ──► roughcut ingest ──► footage.md + contact sheets ──► Claude reads, asks, storyboards
                     (whisper, cuts,                                           │
                      pauses, proxies)                                         ▼
Resolve ◄── timeline.fcpxml + .srt + labels/ ◄── roughcut build ◄── plan.json (what, where, why)
   + preview.mp4, left_out.mp4, report.md (style check vs your taste, warnings, import steps)
```

## How the pieces fit

- **Your footage** stays where it is (any folder, any number of cameras). RoughCut only reads it.
- **A workspace** (e.g. `~/Vlogs`) holds your taste, your projects and a cache. You open Claude Code there.
- **This repo** is installed once as the `roughcut` command plus a Claude Code skill. The skill is
  what teaches Claude Code the workflow; the command is what Claude runs.
- Claude Code can't watch video, so ingest turns footage into things it can read: word-level
  transcripts with pauses, camera cuts and loud moments marked, and labelled contact sheets.

## Install (macOS, Apple Silicon)

```bash
brew install ffmpeg yt-dlp
git clone https://github.com/hjtan03/RoughCut && cd RoughCut
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[mlx]"            # mlx-whisper runs transcription on the Apple GPU
roughcut skill install              # makes the skill available to Claude Code
roughcut init ~/Vlogs && cd ~/Vlogs
roughcut doctor
```

Intel Macs / Linux: `pip install -e ".[whisper]"` (faster-whisper) instead of `[mlx]`. The first
transcription downloads the Whisper model (`large-v3-turbo`, ~1.5 GB) once.

Label presets look best with these free fonts installed: Playfair Display, Fredoka, Caveat, Jost
(fonts.google.com). Missing fonts fall back to a system font and `doctor`/the report say so.

## Use it with Claude Code

```bash
cd ~/Vlogs && claude
```

> Learn my style from these: https://youtu.be/… https://youtu.be/…

> Edit my Taipei trip, the footage is in ~/Movies/Taipei 2026. About 15 minutes.

Claude runs `ingest`, reads everything, asks its questions, shows a storyboard, writes the plan, builds,
checks its own cuts on contact sheets, and tells you where the timeline is. Then:

> 3:12 is too long, and bring back the bit where Sam drops the boba

It maps your times back to the plan (`roughcut where`), edits and rebuilds into a new version folder.

## Import into Resolve

**File → Import → Timeline…**, pick `out/vN/<title>.fcpxml`, keep *Automatically import source
clips into media pool* ticked. Captions: **File → Import → Subtitle…**, pick the `.srt` and drop it at
the start of the timeline. `report.md` in the same folder lists anything to check.

## Commands

| | |
|---|---|
| `roughcut init <dir>` | create a workspace |
| `roughcut doctor` | check ffmpeg, transcription, fonts, yt-dlp, skill |
| `roughcut new <project> <folders…>` | create a project (clips ordered by capture time across cameras); run again to add footage |
| `roughcut ingest <project>` | transcribe + analyse every clip (cached per file) |
| `roughcut pack <project>` | `analysis/footage.md` + contact sheets |
| `roughcut draft <project>` | heuristic plan: all talking (retakes dropped), b-roll trimmed |
| `roughcut check <project>` | validate the plan, warnings, style check; writes nothing |
| `roughcut build <project>` | FCPXML, captions, labels, chapters, preview, left-out reel, report → `out/vN/` |
| `roughcut where <project> <time>` | which plan item / source clip / words are at a time in the edit |
| `roughcut frames <project>` | contact sheets of every cut, for checking by eye |
| `roughcut style add <link\|file>` / `style build` / `style list` / `style weight` | learn taste from references |
| `roughcut taste show\|add\|rm\|keys\|style\|lint` | your rules and label styles |
| `roughcut process <folder>` | no-AI one-shot: new + ingest + draft + build |
| `roughcut clean [--all]` | delete preview/reel render caches (and analysis no project uses) |
| `roughcut clean --cache` | show what the cache holds and how big it is, by kind and by project; deletes nothing |

## What the build guarantees

- Cuts land on the quietest frame near the requested time, never inside a word.
- Pauses ≥ 0.45 s and true fillers (um, uh, er, hmm) inside talking are removed; laughs and other
  loud reactions are kept. Words like "like" or "you know" are never auto-removed.
- A range that crosses a camera cut inside a file is split there; slivers of the neighbouring shot
  and camera flashes never get through; a cut edge within a frame of a camera cut snaps onto it.
- Jump cuts in talking alternate 100% / punch-in (scale from your taste).
- Labels, captions and markers are anchored to source time, so they follow the edit and never appear
  before the words they belong to.
- Exact rational frame math: mixed frame rates, drop-frame timecode and embedded start timecode are
  handled; spine items are frame-contiguous with no drift. Variable-frame-rate phone clips are
  conformed to their nominal rate.
- FCPXML 1.9 that validates against Apple's DTD; every build is self-checked before it's written.
- Builds never overwrite: `out/v1`, `out/v2`, …

## A whole trip

- `roughcut ingest` can be stopped with Ctrl-C at any point and run again: clips that were finished
  are skipped, and work that had finished for unfinished clips (a proxy, camera cuts, a transcript)
  is kept. No half-written file is ever taken for a finished one.
- New files in the footage folder are picked up by the next `ingest`; existing clips keep their ids
  and are not analysed again.
- It ends with what it did and where the time went, e.g.
  `5 analysed, 20 already done, in 0:33.7 (work: proxies 1:13.6, transcription 0:23.9, camera cuts 0:07.1)`.
- Ingest speed is set by the video decoder. On an Apple Silicon Mac, 4K HEVC decodes at roughly 10–12×
  real time however many clips run at once, so two hours of 4K takes ten minutes or more.
  `ingest_workers` (default 4) and `render_workers` (default: half the cores) are in `roughcut.toml`.
- Preview and reel pieces are rendered several at a time and cached: a rebuild after a small plan
  change renders only the pieces that changed.

## Limits

- Claude sees frames and transcripts, not motion or audio quality. It can't judge music, voice tone or
  anything that happens between sampled frames; the preview is for you to watch.
- Labels are rendered as ProRes 4444 clips (3–5 MB per second at 1080p) into `projects/<name>/labels/`,
  shared by every build of that project. Style changes need a rebuild, or restyle them in Resolve.
- Audio crossfades, the final mix and colour happen in Resolve. Music is placed at a fixed gain; duck it
  under talking in Fairlight.
- FCPXML import is tested against the spec and the DTD, not against every Resolve version: import
  the first timeline from a new setup and spot-check a few cuts before going further.
- Photos and stills in the footage folder are not used yet.

## Development

```bash
pip install -e ".[dev]"
pytest                                   # unit + end-to-end on synthesized footage (needs `say` or espeak-ng)
ROUGHCUT_FCPXML_DTD=/path/FCPXMLv1_9.dtd pytest tests/test_e2e.py   # also validate against Apple's DTD
python samples/make_test_footage.py samples/raw                    # test clips with true word timings
```

Layout: `cacheinfo` (cache sizes) · `media` (probe, proxies) · `audio` (voice-band energy, VAD) · `transcribe` (mlx / faster-whisper /
sidecar) · `shots` (camera cuts, flashes, punch-ins) · `analyze` (cached per file) · `pack` (footage.md,
sheets) · `plan` (schema) · `build` (snapping, tightening, punch-ins, anchors, frame math) · `draft`
(heuristic plan, retakes) · `fcpxml` · `overlays` (labels) · `deliver` (srt, chapters, preview, reel) ·
`style` / `taste` / `metrics` (references, rules, style check) · `report` · `pipeline` / `cli` ·
`skill_data/roughcut` (the Claude Code skill).
