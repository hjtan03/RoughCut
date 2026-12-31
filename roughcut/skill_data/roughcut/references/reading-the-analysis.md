# Reading footage.md and report.md

Everything you know about the footage comes from `projects/<name>/analysis/footage.md` and the
contact sheets; everything you know about a build comes from `out/vN/report.md` and the QA sheets.
This file explains every signal in both. Times are always seconds in the source file.

## footage.md, top of the file

- **Index table**: one row per clip. `missing` = the file was moved or deleted; `unreadable` = ingest
  could not analyse it. Neither can be used in a plan: tell the user which clips these are.
- **`## Scenes`**: clips grouped by when and where they were shot (camera off for 20 minutes, or moved
  400 m when the clips carry a GPS position). The sentence above the table says how much it had to go
  on: "capture time and GPS position", "GPS position on 4 of 9 clips", or "capture time only". The
  `starts because` column says why each scene began (`3.7 h later`, `1.2 km away`). Times are each
  camera's own clock: with two cameras set differently, scenes interleave wrongly; say so if the order
  looks impossible. A scene named `Scene N` or `Scene N, 35.66N 139.70E` has no name yet, see
  [editing-craft.md](editing-craft.md).
- **`## Separate audio`** (only when audio files sit in the footage folder): each audio file and the
  clips it was recording during, with where the clip starts inside the audio file, a confidence
  (`high` or `medium`; `no clip matches it` when nothing lined up, which is reported and never guessed) and which of the two the
  transcript was made from. Where that is the mic and someone talks in the clip, the timeline and
  preview play the mic too, with the camera clip muted under it (not under a voiceover line: there the
  camera's sound stays, lowered). Which clips do, and why the others do
  not (the usual reason: the audio file carries a recorder's start time), is in report.md after a build,
  under "Separate mic".

- **`## Said in more than one clip`** (only when there are any): lines of five words or more that come
  back (nearly) the same in another clip, with every place as `clip second`. Compare the takes and use
  one; the draft only compares takes inside one clip and would keep them all.

## footage.md, one section per clip

Header line, in order: capture time (camera clock, UTC) · length · frame rate · size · share of
speech · number of shots, then only when they apply:

| in the header | meaning | what to do |
|---|---|---|
| `talking -24 LUFS` | how loud the talking is. The build levels every talking clip to about -16. | Nothing. Below -28 the clip is too quiet to reach the target and will hit the gain limit, see "Check these". |
| `portrait` | taller than wide | It is pillarboxed in a landscape timeline. Use it only if the moment is worth it. |
| `VFR` | phone clip with an uneven frame rate | Conformed automatically; mention sync on takes over a minute. |
| `no audio` | no sound at all | B-roll only. |
| `HDR (HLG)` / `HDR (PQ)` | HDR footage | Cut as normal. Sheets and preview look washed out: do not judge exposure from them. |
| `scene: Harajuku` | the scene this clip is in (only with two or more scenes) | Chapters and place labels. |
| `35.67N 139.70E` | where it was shot | For the user to recognise the spot. Never guess a place name from it. |
| `(MISSING: …)` / `(NOT ANALYSED: reason)` in the heading | the file is gone / could not be read | Leave it out of the plan and tell the user the reason. |

Lines under the header:

- `mic zoom_0007.wav: clip starts 137.250 s into it, confidence high · transcribed from the mic (speech
  31 dB above background on the mic, 12 dB on the camera)`: the separate recording that goes with this
  clip, and why the transcript came from the mic or the camera. `(to about 5 ms)` = the exact
  alignment could not be confirmed; `clocks drift N ms over the clip` = the two recorders ran at
  slightly different speeds. Both matter only once the mic is in the timeline.
- `sheets: …`: the contact sheets to open (`C001_01.jpg`, `_02` … for long clips). One frame every
  few seconds, each stamped with clip and source time. The grey quote under a frame is what is said
  within about a second of it; blue `shot 12.4–30.0s` marks the first frame shown of each shot.
  `analysis/overview_01.jpg` … show every clip on a few pages: three frames each (start, middle,
  end), with its length and first words, `dark` when the whole clip is too dark. Look at those first.
- `dark shots: 12.0–15.5`: too dark to use unless the moment matters (brightness under 22 of 255).
  `roughcut broll` leaves them out of its ranking and says how many. If you use one, `check` warns
  and names it; if you leave out one that carries the story, name it to the user: it may be
  recoverable in grading.
- `b-roll 41.2–58.0: best 46.1–49.6 · sharp 71 · steady 64 · exposure 90 · smooth 80 · score 72`: a
  stretch nobody talks over, and the best-looking 1–3.5 s inside it. All scores are 0–100, higher is
  better: `sharp` in focus, `steady` no shake, `exposure` nothing blown out or crushed, `smooth` even
  camera movement. `score` combines them. Take b-roll from the `best` window. Compare scores inside one
  clip; across clips `sharp` depends on the subject (a plain wall scores low in perfect focus), so
  still look at the sheet. `not scored` = the picture could not be measured: judge by the sheet.
  `roughcut broll <name>` ranks every candidate in the project and writes
  `analysis/broll_picks.jpg` (the best and the worst picks side by side): open it before choosing
  b-roll for a montage. On that sheet `#1 of 300` is the rank among all candidates and
  `(free 32.4–48.0s)` the whole stretch nobody talks over. When you need a longer shot than `best`,
  extend from `best` inside the free stretch, and look at the sheet for that part.

The transcript:

| line | meaning |
|---|---|
| `[8.88–11.48] It was pretty relaxing.` | words, with source times |
| `word?` | the recogniser was unsure of this word. Check before quoting it in a label or caption. The mark comes after the word's punctuation (`uh,?`). An unsure filler needs nothing: tightening removes it. |
| a lone `you.` / `Thank you.` / `Bye.` in a stretch the sheet shows as silent, often a fraction of a second long | the recogniser guessing at noise, not speech. Leave it out, and do not caption it. The draft treats it as talking: remove those items. |
| `✗ [48.00–48.90] left out: “you.” (no voice heard there)` | a line the recogniser wrote that is not in the transcript, because no voice was heard there (or it repeated itself). Mostly guesses at silence. If one reads like something the person would say there, tell the user the clip and time and let them listen; do not quote or caption it on your own. |
| `‖ 1.8s` | a pause. Inside a kept range, pauses of 0.45 s or more are removed by the build. |
| `♪ 25.0–25.6 loud, no speech (-19 dB)` | laugh, cheer, music, traffic. Kept by the build. Often worth keeping on purpose. |
| `~ 25.2–25.5 filler?` | a steady voice with no word on it: an "ummm" the transcript left out. The build cuts it inside a tightened range. If the sheet or the context says it is something else (humming, a held note, someone singing), protect it with `"tighten": false` on that item. With `audio_fillers` off the line ends `(left in)`: the build will not cut it, trim around it by hand if it should go. |
| `── shot 1: 0.0–30.0s, still, brightness 127 ──` / `── cut 12.40 · shot 2: … ──` | the first shot of the file / a camera cut inside it. Motion is `still`, `moving` or `fast motion`; brightness is the mean of the picture, 0 (black) to 255. |
| `(no speech)` | the clip has no words: b-roll |

## Cutting inside a sentence

footage.md times are per line, not per word. For a cut inside a line (a two-second teaser moment,
trimming around one word) ask for the words:

- `roughcut words <name> --find "the best tofu ever"` finds the phrase in every clip (add
  a clip id to search one) and prints the plan item for exactly those words, ready to paste, and the
  range a build makes of it. Capitals, punctuation and ums in between do not matter.
- `roughcut words <name> C001 8-17` lists every word from 8 to 17 s of the clip. Use `in` of the
  first word you want and `out` of the last one, as printed; do not add a margin, the build finds
  the quiet frame around them.

`·` in the gap column, or `! … runs straight into …`, means there is no silence there: the cut can be
heard. Prefer a neighbouring word with a gap before it, or put a `review` note on the item. A phrase
of 0.2 s or less is too short to be a shot. `(times are a guess: listen here)` = the recogniser gave the
word an impossible length; do not cut right next to it.

If `check` still warns `in point 5.30s was inside "worth"; moved to 5.22s (before the word)`, the time
in the plan is not a word edge: look it up. On an **in** point, `moved to … (after the word)` means
that word is now cut off the front of the item.

## report.md, after every build

Read it top to bottom before telling the user the build is ready.

- **`## Files`** and **`## Import into DaVinci Resolve`**: what was written and the steps to give
  the user. Also in the folder and not listed in the skill elsewhere: `chapters.txt` (YouTube
  chapters), `timeline.json` (the numbers behind this report), a copy of `plan.json`, and
  `out/LATEST` (the name of the newest version).
- **`## Timeline`**: one row per piece: item number, timecode, length, clip, source range, your
  `why`. Rows that repeat a number with an empty `why` are later pieces of the same item (split by a
  removed pause or filler, or a camera cut). The last column: `1.12x` = punch-in, `+3.5 dB` = the
  loudness gain (plus your `volume_db`), `muted`, and `⚑ text` = your `review` note on that item.
  An item with `"tighten": false` is not marked; it simply has no rows under "Tightened".
- **`## Labels`** (timecode, length, text, style; `place (changed: size)` is a preset with your own
  `size`) and **`## Markers`** (your `markers` as written, and
  every REVIEW marker with the `REVIEW:` prefix).

- **`## Check these`**: things the build could not decide for you. Read every line. `fonts not
  installed, labels used a fallback: …` = labels were drawn in another font; tell the user (the
  fonts are free, `roughcut doctor` lists them). The loudness line
  reads `C001: talking measures -24.1 LUFS; its -2.7 dBTP peak (ceiling -1 dBTP) holds the gain at
  +1.7 dB, so it lands at -22.4 LUFS instead of -16`: the clip is quieter than the others because one
  loud moment in it (a laugh, a bump) leaves no room to turn it up. Tell the user which clips these
  are; the fix is a limiter in Resolve, not the plan. A miss under 1 dB (`lands at -16.1 LUFS
  instead of -16`) cannot be heard: do not send the user to fix it, say at most that N clips are
  within 1 dB. The other form, `the 12 dB gain limit holds the
  gain…`, means the clip was recorded far too quiet (or too loud).
- **`## Dialogue loudness`**: one row per clip: measured talking, true peak, the gain applied and
  where it lands. `⚑ gain limit` / `⚑ true-peak ceiling` mark the clips from "Check these".
  `no speech` clips are unchanged. A `volume_db` you set in the plan is added on top of this gain.
- **`## Tightened`** → **`### Fillers removed`**: every filler that was cut, with its source time and
  the timecode of the cut. `Um,` = a word from the transcript; `(heard 25.19–25.53s, no word)` = cut
  from the sound alone. Tell the user how many of each were cut, and that the second kind is the one
  to listen to first. To put one back: an item with `"tighten": false` over that range, or split the
  item around it.
- **`### Possible fillers left in`**: a steady "uhh" inside a word that lasts much longer than its
  letters. It was **not** cut, and each one has a `REVIEW: possible filler inside "so" (C004
  12.10–12.62s), left in` line under "Markers". List them for the user with the others.
- **REVIEW notes** (under `## Markers`) come from two places: the `review` key you wrote on a plan item,
  and the possible fillers above. Tell the user the total and give them the timecodes: Resolve drops
  markers when it imports an FCPXML, so nothing on the timeline points at them.
- **`## Tightened`** opens with `Removed inside the kept ranges: fillers 3.6s, …`: seconds removed
  by kind (fillers, pauses, dead air before the first or after the last word of an item).
- **`## Lines left out of the transcript`**: dropped lines (see `✗` above) inside ranges this edit uses, and
  whether that stretch was kept, partly cut or cut. Show the user any that read like real speech.
- **`## Not used`**: everything left out, by clip and time; it is all in the left-out reel. The list
  stops after 80 ranges (`… and 141 more`); the reel always holds all of it.

One thing has three names: the `review` key in the plan, a `⚑ text` flag in the Timeline table, and a
`REVIEW:` line under Markers. `⚑ gain limit` /
`⚑ true-peak ceiling` under "Dialogue loudness" are a different thing: loudness, not a note.

## Measuring tightening against the user's ear

If the user says the cuts are wrong often ("it keeps cutting my breaths", "it misses my ums"), one
example is not enough to change a setting. Ask them to label two or three clips in Resolve: put the
clips on a timeline whole, add markers named `um` (or `uh`, `filler`), `dead` (or `pause`), `cut`
(a cut belongs on this frame) and `keep` (or `no cut`: nothing here may be removed), then
File > Export > Timeline as FCPXML. (Resolve 21 is reported to leave markers out of that file. If `eval`
says there are none, ask for the clip names and times in chat instead.) Run `roughcut eval <name> <labels.fcpxml>`. It prints recall and
precision for fillers and dead air and which labels were missed. The first run becomes the baseline;
after a settings change, run it again: `REGRESSION` and exit code 1 mean the change made a labelled
spot worse. `--accept` stores a new baseline; only use it when the user agrees the new result is better.

## Settings the user may ask about (`roughcut.toml`)

Change these only when the user asks; say what you changed.

| setting | default | effect |
|---|---|---|
| `audio_fillers` | true | cut "ummm"s that have no word in the transcript. `false` = only transcript words are cut. |
| `fillers` | um, uh, er, hmm… | the words treated as fillers (English) |
| `min_pause` / `pause_keep` | 0.45 / 0.12 | shortest pause removed / breath kept on each side |
| `normalize_loudness`, `loudness_target`, `loudness_max_gain`, `loudness_peak_ceiling` | true, -16, 12, -1 | dialogue levelling and its two limits |
| `scene_gap_minutes` / `scene_distance_m` | 20 / 400 | what starts a new scene. Re-run `pack` after changing. |
| `mic_sync` | true | line audio files in the footage folder up with clips |
| `mic_in_timeline` | true | where the mic was the cleaner one and someone talks, the timeline plays it and mutes the camera clip |
| `video_encoder` | auto | H.264 encoder for proxies, preview and reel. `auto` = hardware for proxies, x264 for preview and reel pieces (faster, because many are made at once). `libx264` or `h264_videotoolbox` forces one for everything. Never affects the Resolve timeline, which uses the original files. |
| `ingest_workers` / `render_workers` | 0 (automatic) | how much runs at once |
