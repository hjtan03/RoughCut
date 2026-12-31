# Changelog

## 2.3.2 (2026-12-31)

What the first import into Resolve 21 settled, and the three things that waited for it. Numbers are pull
requests. After updating, run `roughcut skill install` once.

- **What Resolve 21 did with a RoughCut timeline is written down** (#83): `docs/resolve-compatibility.md` has a
  new level, **seen**, and a table of what was written against what arrived. The timeline starts at
  00:00:00:00; a 59.94 fps DJI clip with drop-frame timecode linked and cut on the right frame; 30 fps on a
  59.94 timeline was exact; black, the voiceover with the camera lowered under it, the small framed picture,
  bars, blurred sides and a three-line label all arrived; a folder with an accent, Japanese and an emoji
  linked; markers did not arrive. `check` no longer warns about whole-rate clips on a 29.97 or 59.94 timeline.
  It still warns about 29.97-type clips on a 30 timeline, which nobody has tried.
- **The notes as timeline markers** (#84): Resolve drops the markers in an FCPXML, so every build writes
  `<name>_markers.edl` beside it: REVIEW notes red, warnings yellow, the rest blue. In Resolve: right-click
  the imported timeline, *Timelines → Import → Timeline Markers from EDL…*. report.md has the steps. The
  import itself has not been seen yet.
- **A separate mic plays in the timeline** (#85): where the mic was the cleaner of the two and someone talks,
  each piece gets the mic's recording as its own clip under the picture, levelled from the mic, and the camera
  clip stays, muted. Clips nobody talks in and pictures under a voiceover line keep the camera's sound. The
  preview plays the same. report.md lists which clips play which and how to go back;
  `mic_in_timeline = false` turns it off. Held back: an audio file that carries a recorder's start time stays
  out of the timeline, and the report says so. Lip sync on a mic clip has not been watched in Resolve.
- **One rule for drop-frame timecode** (#85): a clip written `01:00:00,00` was counted drop-frame and called
  non-drop in the file, and `;` on a whole-rate clip the other way round. Where a clip is placed does not
  change.
## 2.3.1 (2026-12-30)

What 2.3.0 needed to read a taste the way it was meant, and footage on an external drive. Numbers are pull
requests. After updating, run `roughcut skill install` once.

- **A taste rule can be a range** (#79): `roughcut taste add "opening pace" --key pacing.opening_cuts_per_min
  --range 25.5 30.5`. Inside the range is fine, outside is not. One number is still checked loosely, as before.
  2.3.0 read a range as its middle.
- **A taste rule can be for one way of editing** (#79): `--only voiceover` or `--only no-voiceover`. An edit made
  the other way is not checked against that key at all, and `check` and report.md say so in one line.
- **References without captions stay out of the talking target** (#79), and only out of that: read from the
  sound, a video with music under it says 97 % talking. `style build` names the ones it left out.
- **A measured reference does not need its video** (#79): after deleting `video.mp4`, the same `style add` only
  fetches captions that were refused the first time, and reads the talking again from them and the kept sound.
- **Footage on an external drive** (#80): when the drive is not connected, every command says so in one
  sentence (`the drive “T7” is not connected: 212 of this project's 212 clips are on it … Connect it and run this
  again`) where 2.3.0 printed a "file is missing" line per item or said the project had no b-roll. `status`
  still counts what was analysed and says `next: connect the drive`. Nothing is copied and no path is changed.
  The guide has a section on it.
- report.md no longer says Resolve will pillarbox an upright clip that was given blurred sides (#80).

## 2.3.0 (2026-12-30)

Two ways to edit a project, with your voiceover or without, from one first pass over the footage. Numbers are
pull requests.

A plan without a storyboard, a mode or a `frame` builds to the same timeline as in 2.2.1. After updating, run
`roughcut skill install` once: the skill is what starts the new workflow.

### Two ways to edit (#70, #71, #72, #73)

- **The first pass is a file.** `storyboard.json` holds the story, the one question the video answers, and the
  beats: what each is for, which clips it uses, and what carries it (talking on camera, voiceover, text, music).
  `roughcut storyboard <project>` checks it; `--brief` prints it the way it is shown to you.
- **`roughcut mode <project> voiceover|no-voiceover`.** Each way of editing has its own plan, kept in `plans/`.
  Switching does not redo the first pass, and switching back brings the earlier edit and its last build back.
- **Voiceover.** The script is `projects/<name>/script.md`: numbered lines, yours to change, with `[BLANK: …]`
  where only you know the fact. An item with `"vo": 3` plays under line 3 and is sized to it: at 145 words a
  minute until there is a recording (`voiceover_wpm`), to your reading afterwards. Talking on camera, music
  sequences and cards keep their length.
- **`roughcut voiceover show|page|match`.** `page` writes `recording-page.html`: thumbnails, the numbered line,
  seconds and tone for each beat, and a plain view to read from; it prints. `match` listens to whatever is in
  `projects/<name>/voiceover/` (one long take or many files, any order), uses the last complete take of each
  line, and lists lines that are missing, uncertain or worded differently, false starts, and what you said that
  was not in the script. Numbers match written out or in digits.
- **The re-edit is the next build**, as a new `out/vN`. The pictures are re-timed around the voice; the voice is
  never stretched. It sits on its own audio track, levelled to the dialogue target, with camera sound and music
  lowered under it; it is in the preview, drives the captions and counts as talking. A line nobody read is left
  out with its pictures, or shown as a short text card. `build --scratch-voice` puts a computer voice in the
  preview only, never in the FCPXML.
- **Without voiceover** is its own edit: what is said on camera, short text cards (`{"card": "…"}`), labels and
  music sequences. "I'm feeling lazy" runs it start to finish and lists its assumptions in report.md.
- **`roughcut status`** shows the stage: first pass, waiting for recording, recording matched, re-edited.

### Found by trying both on 150 clips (#77)

- `check` prints where the time goes (talking, under the voiceover, pictures, each section) and compares the
  length with the one the storyboard asks for. `storyboard` no longer prints the sum of whole clips as a
  beat's length.
- `pack` writes overview pages (`analysis/overview_NN.jpg`): every clip, three frames each, 20 to a page.
  footage.md says how much b-roll there is and how much is too dark; `check` names an item too dark to read.
- The draft drops a false start said without a pause. `words --find` reads a number as footage.md prints it.
  `frames --big` for small text. A build says when its cut is the same as the last version's.

### Style

- **Dish label** (#74): `{"text": ["豚骨ラーメン", "Tonkotsu ramen", "¥980 ($6.50)"], "style": "dish"}` is three
  lines in one label. Label styles gain `lines` (a size, colour or font per line) and `max_width`.
- **Frame treatments** (#75): `"frame": "inset"` (the picture small on black), `"bars"` (widescreen bars, one
  clip on V2) and `"blur"` (an upright clip with blurred sides). Resolve cannot blur from an FCPXML, so `blur`
  is rendered as a clip in `projects/<name>/frames/`.
- **Pace** (#76): report.md and the style check give the opening pace (cuts a minute in the first 2 minutes),
  the body pace and the longest stretch without talking, for an edit and for every reference.
- **References** (#69): talking in a reference with automatic captions is read from the words, not from how
  long a line stays on screen (one vlog read 99 %, it is 69 %). A refused caption request no longer loses the
  reference; the same `style add` later fetches only the captions.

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
