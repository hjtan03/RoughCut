# Changelog

## 2.1.0 (2026-12-25)

Everything merged since 2.0.0. Numbers are pull requests.

### What an edit looks like now

- **Fillers.** A low-confidence "um" is cut when there is a voice under it (#21). Word times are
  pulled off silence they were stretched over, so pauses beside them are found (#22). "Ummm"s the
  transcript left out are cut from the sound alone when no word accounts for them; a filler-like
  sound inside a word is left in and gets a REVIEW marker (#23). `report.md` lists every filler
  removed, with source time and timecode. Setting: `audio_fillers`.
- **Dialogue loudness.** One gain per clip so talking lands near -16 LUFS, measured on speech only
  (BS.1770). Held by a ±12 dB limit and a -1 dBTP true-peak ceiling; clips that hit either are
  flagged in `report.md` (#2).
- **B-roll.** Every stretch nobody talks over is scored for sharpness, shake, exposure and
  smoothness, and the draft takes the best 1–3.5 s of it. `roughcut broll` ranks them and makes a
  sheet of the best and worst picks (#26).
- **Scenes.** Clips are grouped by capture time and GPS position; the draft uses scenes as
  sections, chapters and place labels. `roughcut scenes` lists and names them (#28).
- **A separate mic.** Audio files in the footage folder are lined up with the clips they recorded
  during, and transcripts come from the cleaner of the two. `roughcut mics` shows the matches.
  The timeline still plays the camera's audio (#29).

### New commands

- `roughcut selftest`: a 9-second timeline with a checklist, for checking a Resolve import (#6).
- `roughcut eval`: scores tightening against `um` / `dead` / `cut` / `keep` markers placed by ear in
  Resolve, and fails when a later run is worse than the stored baseline (#24).
- `roughcut broll`, `roughcut scenes`, `roughcut mics` (above), `roughcut clean --cache` (#27).

### Whole trips

- Ingest can be stopped and resumed without redoing finished work; it reports what it did and where
  the time went. Picture work runs four clips at a time (#27).
- Preview and reel pieces render in parallel and in x264 by default (`video_encoder = "auto"`): about
  four times faster on 150 clips. `render_workers`, `ingest_workers` (#27).
- An unreadable clip is skipped with one line and the rest of the project carries on (#5). Empty,
  cut-off, audio-only and same-named files, HDR and non-English footage are handled or skipped with a
  reason (#25).

### Fixes

- `where`: correct Resolve timecodes at 29.97 / 59.94 fps and with the playhead parked on a cut (#4).
- 30 fps phone clips are read as 30, not 29.97, and camera cuts are timed on the clip's own frame
  grid (#11). A clip is as long as its picture, not its longest stream (#20).
- One source per file however its path is spelled (#9). A file replaced on disk is analysed again
  (#10). A sidecar transcript added or edited later is read (#12). Proxies are remade when
  `proxy_height` changes (#17).
- Cache files are written all-or-nothing, and a damaged one counts as missing (#16). Preview and reel
  pieces are keyed on what is really in the picture (#15). Labels follow the font that is drawn, and a
  half-made label is never reused (#18).
- Wrong types in `roughcut.toml` (#13) and `plan.json` (#14) are reported by name, never as a
  traceback. Anchors cannot land before the timeline, and unreadable music is a numbered plan error
  (#19).
- Rendering works under folder names that contain an apostrophe (#7).
- `roughcut <command> --help` no longer prints "Error: 0" and exits 1. `doctor` names the encoders
  really used.

### Project

- Tests on macOS and Ubuntu, Python 3.11 and 3.12, with FCPXML DTD validation (#3, #8, #30).
- The Claude Code skill explains every mark in `footage.md` and every section of `report.md`
  (`references/reading-the-analysis.md`).

## 2.0.0

RoughCut v2: a Claude Code skill plus frame-exact DaVinci Resolve timelines (#1).
