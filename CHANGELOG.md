# Changelog

## 2.2.1 (2026-12-29)

**Update if you use `style rm`.** In 2.2.0 and earlier, `roughcut style rm /some/folder` deleted that folder,
and `style rm ../..` the whole workspace. Numbers are pull requests.

The same plan gives the same cuts as 2.2.0, with one exception: an in point on a word shorter than 0.03 s (#64).

### Safety (#60)

- `style rm` only removes a style reference. `new`, `build --version` and `style` take plain names: no leading
  dot, no `/`, `\`, `:` or `~`.
- `clean --all` and `skill install` only delete what RoughCut made. `selftest`, `process` and `build --version`
  no longer overwrite existing work; `process --force` replaces a plan.json on purpose.
- Links and ids in a workspace somebody else prepared cannot lead a write out of it.
- A badly damaged clip, a named pipe or a key typed during ingest no longer hangs it or cuts a clip short.
- Damaged or wrong project files, sidecars and label styles are one line that names the place.
- yt-dlp from 2026.6.9 (CVE-2026-50023). Pillow 13 is allowed.

### New

- `roughcut status <project>`: what is analysed, what waits for review, how the last run ended and what to run
  next. A log file per run in `projects/<name>/logs/` (the last 20 are kept). `-q` hides progress; `-v` shows
  everything, including the traceback of an error. Errors are one line that says what to do (#62).
- `roughcut words <project>`: word times for a cut inside a sentence (#64).
- `check` and report.md warn about what DaVinci Resolve is reported to drop or misread. `eval` takes the folder
  Resolve and Final Cut export (#65).

### Faster

- Ingest of 4K clips needs half the memory (1.7 GB instead of 3.5 GB). A rebuild of a 150-clip edit takes about
  15 s instead of 39 s (#63).

### Reports and captions (#66)

- report.md keeps the reason of an item that follows another from the same clip.
- footage.md lists lines that were said in more than one clip.
- "20 ,000" in transcripts and captions is "20,000". `"case": "none"` draws a label as typed.

### Code

- Unused functions, copies of helpers and the unused setting `fcpxml_version` are gone; a `roughcut.toml` that
  still has it loads as before (#61).

## 2.2.0 (2026-12-28)

Fixes found by reviewing 2.1.0 and by giving a fresh agent nothing but the skill and a 150-clip project
to edit. Numbers are pull requests.

After updating, run `roughcut ingest <project>` once on projects you already have (#35).

### What an edit looks like now

- An in or out point 0.01 to 0.03 s inside a word's edge no longer cuts into the word (#53).
- A transcript line with no voice at all under it is dropped, however confident ("you." in a silent
  shot). Every line left out of a transcript, for whatever reason, is listed in footage.md with its time,
  text and reason, and in report.md when it sits inside the edit (#49).
- A spoken caption line never runs across two plan items (#47).
- A run of exactly the minimum length counts wherever it starts (#51).
- A clip is flagged for loudness only when it lands more than 0.5 dB off the target (#48).

### Ingest and the cache

- Clip lengths and frame rates stored by an older version are read again (#35).
- A transcript is current only when it was made with these settings (#37); picture quality is measured
  again when the proxy changes size (#41).
- A misspelt `transcriber` or a full disk stops ingest with one message and exit code 1, instead of one
  warning per clip and "Done" (#39).
- An ingest with nothing to do no longer measures every clip again (#42).
- A separate mic is lined up only when something will be transcribed, and `clean --all` keeps its
  files (#43).

### Commands and reports

- `frames --at` takes the times `where` takes and keeps the cut sheets; new: `frames --labels`. `where`
  past the end exits 1 (#46).
- Taste rules that set a setting now also apply to `eval`, the draft and the b-roll list (#36).
- Setting values are checked, not only their types, and a TOML syntax error names the file (#45).
- footage.md marks a wordless hum as cut only when the build cuts it (#44).
- `doctor` reports the encoders really used, whether the speech model is on disk, and the filler and mic
  settings (#32). The encoder list is asked for once (#33).
- A clip that ingest skipped no longer breaks `build` through the left-out reel (#34).
- 59.96 s is printed as 1:00.0, not 0:60.0 (#52).

### Documentation and tests

- The skill covers the gaps the fresh agent hit: cuts inside a sentence, what the QA sheets show, every
  section of report.md (#40).
- 130 tests pin the frame, snap and tighten rules (#50).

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
