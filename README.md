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

`-e` keeps the install in step with the clone (and with the skill, which is linked from it). A plain
`pip install ".[mlx]"` works too; after it, use `roughcut skill install --copy`.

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

Claude runs `ingest`, reads everything, shows a storyboard (the story, the one question the video
answers, the beats), asks whether you want to narrate it, writes the plan, builds, checks its own cuts on
contact sheets, and tells you where the timeline is.

There are two ways to edit, chosen per project, and you can switch later:

> Edit my Tokyo trip with voiceover

Claude asks a few questions about what the footage cannot show, writes a numbered script, builds a
first pass timed to it, and gives you a page to record from. Drop your recording into
`projects/tokyo/voiceover/` and say so: the pictures are re-timed to how you read.

> Edit my Tokyo trip, no voiceover &nbsp;&nbsp;·&nbsp;&nbsp; I'm feeling lazy, just edit my Tokyo trip

A different edit that tells the story with what you said on camera, short text cards, labels and
music. "I'm feeling lazy" means no questions at all: the assumptions are listed in the report.

Then, either way:

> 3:12 is too long, and bring back the bit where Sam drops the boba

It maps your times back to the plan (`roughcut where`), edits and rebuilds into a new version folder.

## Import into Resolve

**File → Import → Timeline…**, pick `out/vN/<title>.fcpxml`, keep *Automatically import source
clips into media pool* ticked. Captions: **File → Import → Subtitle…**, pick the `.srt`, then right-click it
in the Media Pool and choose *Insert Selected Subtitles to Timeline Using Timecode* (dropping it puts the
first caption where you drop it). Notes: right-click the imported timeline in the Media Pool, **Timelines →
Import → Timeline Markers from EDL…**, pick `<title>_markers.edl` (Resolve leaves markers out of the timeline
file). `report.md` in the same folder lists anything to check. What Resolve keeps
and drops: [docs/resolve-compatibility.md](docs/resolve-compatibility.md).

## Commands

| | |
|---|---|
| `roughcut init <dir>` | create a workspace |
| `roughcut doctor` | what this workspace will really use: ffmpeg, encoders, Whisper model (downloaded or not), fillers, loudness, mic sync, fonts, skill |
| `roughcut skill install` | make the skill available to Claude Code |
| `roughcut new <project> <folders…>` | create a project (clips ordered by capture time across cameras); run again to add footage. The folders can be on an external drive: nothing is copied, and commands say when the drive is not connected |
| `roughcut ingest <project>` | transcribe + analyse every clip (cached per file) |
| `roughcut pack <project>` | `analysis/footage.md` + contact sheets, and overview pages of every clip |
| `roughcut storyboard <project>` | check `storyboard.json` (the first pass: story, the one question, beats) and print it as a short list (`--brief`: the list to show you, without clip ids) |
| `roughcut mode <project> [voiceover\|no-voiceover]` | show or choose how the project is edited; each mode keeps its own plan |
| `roughcut voiceover show\|page\|match <project>` | the lines of `script.md` with the time kept for each; write `recording-page.html` (pictures, numbered lines, target seconds, tone, and a script-only view); match the recordings in `voiceover/` to the lines (last complete take of each; lists missing, uncertain and reworded lines) |
| `roughcut draft <project>` | heuristic plan: all talking (retakes dropped), b-roll from the best-scoring window, a section and place label per scene |
| `roughcut check <project>` | validate the plan, warnings, style check; writes nothing |
| `roughcut build <project>` | FCPXML, captions, labels, chapters, preview, left-out reel, report → `out/vN/`. `--scratch-voice` reads unrecorded voiceover lines with a computer voice, in the preview only |
| `roughcut status <project>` | where a project stands: clips analysed or skipped, last build, what to review, the log file if the last run went wrong, what to run next |
| `roughcut words <project> [clip] [from-to] [--find "text"]` | the time of every word, or the plan item for a phrase, for cuts inside a sentence |
| `roughcut where <project> <time>` | which plan item / source clip / words are at a time in the edit |
| `roughcut frames <project>` | contact sheets of every cut, for checking by eye (`--labels`, `--at`, and `--big` to read small text) |
| `roughcut broll <project> [--count 10]` | rank every b-roll candidate by picture quality; sheet of the best and worst picks |
| `roughcut eval <project> <labels.fcpxml> [--accept]` | score tightening against markers you placed by ear; fails if worse than the stored baseline |
| `roughcut style add <link\|file>` / `style build` / `style list` / `style weight` / `style rm` | learn taste from references |
| `roughcut taste show\|add\|rm\|keys\|style\|lint` | your rules and label styles. A rule can give a range (`--range 70 80`) and be for one way of editing (`--only voiceover`) |
| `roughcut selftest <clip or folder>` | 9-second Resolve import check: cuts at known frames, punch-in, mute, black gap, label, marker, with a checklist |
| `roughcut process <folder>` | no-AI one-shot: new + ingest + draft + build |
| `roughcut mics <project>` | separate audio files (an external mic's recording) and the clips they line up with |
| `roughcut scenes <project> [--name N "place"]` | list scenes (clips shot in one place at one time), or name one |
| `roughcut clean [--all]` | delete preview/reel render caches (and analysis no project uses) |
| `roughcut clean --cache` | show what the cache holds and how big it is, by kind and by project; deletes nothing |

`roughcut -q <command>` hides the progress lines, `roughcut -v <command>` shows every step and the traceback of an error. Each run that
works on a project also writes `projects/<name>/logs/<time>-<command>.log` (the last 20 are kept):
the settings it ran with, warnings, skipped clips, how long each stage took, and the full traceback
if something failed. Without `-v` the terminal gets one line about an error; `roughcut status <project>` names the log file
when the last run went wrong.

## What the build guarantees

- Cuts land on the quietest frame near the requested time, never inside a word.
- Pauses ≥ 0.45 s and true fillers (um, uh, er, hmm) inside talking are removed, including "ummm"s the
  transcript left out (a steady voice with no word on it; turn that off with `audio_fillers = false`).
  Laughs and other loud reactions are kept. Words like "like" or "you know" are never auto-removed.
- Every filler that was cut is listed in `report.md` under "Fillers removed" with its source time and
  the timecode of the cut; ones cut from the sound alone read `(heard 25.19–25.53s, no word)`. A
  filler-like sound inside a word is not cut: it is listed under "Possible fillers left in" and gets
  a `REVIEW` note in `report.md`, next to the ones from the plan's own `review` notes.
- B-roll is taken from the best-looking 1–3.5 s of each stretch nobody talks over, not from its start:
  every candidate is scored for sharpness, shake, exposure and smoothness of movement (0–100, in
  `footage.md` and in the draft's `why`). `roughcut broll <project>` ranks them all and writes
  `analysis/broll_picks.jpg`, a sheet of the best and the worst picks.
- A range that crosses a camera cut inside a file is split there; slivers of the neighbouring shot
  and camera flashes never get through; a cut edge within a frame of a camera cut snaps onto it.
- Jump cuts in talking alternate 100% / punch-in (scale from your taste).
- Dialogue is levelled per clip: ingest measures the loudness of the talking in each clip (BS.1770,
  gated, speech only, so wind and room music don't skew it) and the build sets one clip volume so it
  lands near the target (`loudness_target`, default -16 LUFS; never more than ±`loudness_max_gain`,
  default 12 dB, and never so much that the clip's true peak passes `loudness_peak_ceiling`, default
  -1 dBTP). Clips with no speech are left alone. `report.md` lists every gain under "Dialogue
  loudness" and flags each clip that hit a limit with ⚑ (`gain limit` or `true-peak ceiling`), with a
  line under "Check these" saying where its talking lands instead. `footage.md` shows each clip's
  measured level (`talking -24 LUFS`).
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
- `video_encoder` in `roughcut.toml` picks the H.264 encoder for proxies, the preview and the
  left-out reel. The default `"auto"` uses the Mac's hardware encoder for proxies and x264 for
  preview and reel pieces (many small pieces at once is quicker in software: 78 s against 196 s on 150
  clips). `"libx264"` or `"h264_videotoolbox"` forces one for everything. The Resolve timeline is
  never affected: it plays your original files.

## Scenes

Clips are grouped into scenes from what the files themselves say: a new scene starts when the camera
was off for more than 20 minutes, or moved more than 400 m (clips with a GPS position: iPhone always,
DJI and Android when they had a fix; other clips follow time alone). `footage.md` lists them, and
the draft files each item under its scene and starts each scene with a place label that is also a
chapter. Nothing is looked up online, so a scene is `Scene 3, 35.66N 139.70E` until you name it:
`roughcut scenes tokyo --name 3 "Shibuya crossing"`. Names stay with their clips when footage is
added. `scene_gap_minutes` and `scene_distance_m` are in `roughcut.toml`. Times are each camera's
own clock: two cameras set to different times will interleave wrongly.

## A separate mic

Put the mic's own recording (wav, m4a, mp3, flac…) in the footage folder with the video. `ingest`
lines each audio file up with every clip it was recording during, by matching it against the
camera's sound: any offset, exact to well under a frame, with a confidence. One long mic file can
serve many clips. Unrelated audio, music with a steady beat and clips under about four seconds are
reported as "no match" rather than guessed. Transcripts come from whichever of the two is cleaner
(speech furthest above the background), and from the camera when the mic does not cover the whole
clip. `footage.md` and `roughcut mics <project>` show what was matched and why.

Where the mic was the one transcribed and someone talks in the clip, the timeline and the preview
play the mic: its recording is a clip of its own under the picture, on its own audio track, levelled
from the mic's own loudness, and the camera clip is still there with its volume at -96 dB. Clips
nobody talks in keep the camera's sound, and so does a picture under a voiceover line. `report.md` lists which clips play which, and how to go
back (delete the mic clip and raise the camera clip's volume, or `mic_in_timeline = false` for the
whole edit).

**Not yet:** an audio file that carries a start time of its own (a field recorder's clock in a WAV)
is lined up and transcribed, but stays out of the timeline: Resolve places such a file by that time,
and nobody has looked at what it does then. The report says so for each such clip. Lip sync on a mic
clip has not been watched in Resolve either: the first build with one asks you to.

## Limits

- Claude sees frames and transcripts, not motion or audio quality. It can't judge music, voice tone or
  anything that happens between sampled frames; the preview is for you to watch.
- Labels are rendered as ProRes 4444 clips (3–5 MB per second at 1080p) into `projects/<name>/labels/`,
  shared by every build of that project. Style changes need a rebuild, or restyle them in Resolve.
- Blurred sides for an upright clip (`"frame": "blur"`) are rendered into `projects/<name>/frames/` as a
  ProRes clip (about 10 MB per second at 1080p), because Resolve cannot rebuild a blur from the timeline
  file. Widescreen bars and small-on-black stay editable in Resolve.
- Audio crossfades, the final mix and colour happen in Resolve. Music is placed at a fixed gain; duck it
  under talking in Fairlight.
- FCPXML import is tested against the spec and the DTD, not against every Resolve version: import
  the first timeline from a new setup and spot-check a few cuts before going further. `roughcut selftest`
  builds a two-minute check for exactly this.
- Photos and stills in the footage folder are not used yet. Audio files (`.wav`, `.m4a`…) are never
  clips: they are only lined up as mic recordings (see "A separate mic"). An `.mp4` with no picture
  is skipped with a line saying so.
- A file that is empty, cut off or not a video is skipped with one line and the rest of the project
  carries on. Files with the same name in different folders are told apart by folder (`day2/DJI_0001.mp4`).
- HDR footage (iPhone HLG, HEVC 10-bit) is cut like any other and flagged `HDR` in `footage.md`; the
  preview and contact sheets are not tone-mapped, so it can look washed out there.
- Fillers are an English list (`fillers` in `roughcut.toml`). Other languages are transcribed and
  cut on pauses; Japanese, Chinese and Thai are written without spaces between words.

## Development

Changes by version are in [CHANGELOG.md](CHANGELOG.md). How it works inside (modules, cache keys, every
setting): [docs/architecture.md](docs/architecture.md).

```bash
pip install -e ".[dev]"
pytest                                   # unit + end-to-end on synthesized footage (needs `say` or espeak-ng)
ROUGHCUT_FCPXML_DTD=/path/FCPXMLv1_9.dtd pytest tests/test_e2e.py   # also validate against Apple's DTD
python samples/make_test_footage.py samples/raw                    # test clips with true word timings
ruff check . && ruff format --check . && mypy                      # what CI's "lint and types" job runs
```

`pip install pre-commit && pre-commit install` runs the last line before every commit.

### Measuring tightening against your ear

Put two or three clips on a Resolve timeline, whole, and add markers. The marker **name** is the label:

| name | meaning |
|---|---|
| `um` (or `uh`, `filler`) | a filler. Put the marker inside it, or stretch it over it. |
| `dead` (or `pause`) | dead air that should go. Inside it, or stretched over it. |
| `cut` | a cut belongs on this frame. |
| `keep` (or `no cut`) | nothing here may be removed and no cut may land within 3 frames. |

Anything after the first word is a free note (`keep - breath before the punchline`). Other markers are
ignored. Mark every one of each kind in the clips you label: precision counts a removal no label asks
for as wrong. Export with File > Export > Timeline (FCPXML). Resolve 21 is reported to leave markers out of
that export, and to write a folder with an `Info.fcpxml` in it: `eval` takes the folder too, and says so
if there is no marker in it. Final Cut Pro exports them. Then:

```bash
roughcut eval <project> labels.fcpxml
```

Each labelled clip is tightened whole, start to end, whatever plan.json says, and scored: recall and
precision for fillers and for dead air, cuts within 3 frames of a `cut` label, and how many `keep`
labels were cut into. The first run is stored as the baseline in `projects/<project>/eval/<labels name>/`
(`baseline.json`, `history.jsonl` with every run, `report.md` with every label and removal). A later
run that does worse on any label, or removes something new that no label asks for, prints
`REGRESSION` with the list and exits 1. `--accept` stores the current result as the baseline.

Module layout: the table in [docs/architecture.md](docs/architecture.md#modules).
