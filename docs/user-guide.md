# Your first real trip, step by step

From a folder of clips to a rough cut you keep editing in DaVinci Resolve. You talk to Claude Code;
Claude runs `roughcut`. The commands are shown so you know what is happening and can run any of them
yourself. For a day of footage plan about an hour, most of it the computer's.

## 0. Once per computer

```bash
brew install ffmpeg                 # if you don't have it
pip install -e ".[mlx]"             # in the RoughCut folder; use ".[whisper]" on Linux or an Intel Mac
roughcut skill install              # teaches Claude Code how to use it
roughcut init ~/Vlogs               # your workspace: taste, projects, cache
cd ~/Vlogs && roughcut doctor
```

`doctor` prints `ok`, `--` (optional) or `!!` (must be fixed). Missing label fonts are `--`: labels will
work but look different. The speech model (1.6 GB) downloads the first time you ingest.

**Check Resolve once, before you trust it with a real edit.** `roughcut selftest <any clip>` builds a
nine-second timeline and a checklist. Import it, tick the list, and tell Claude about anything that is off.

## 1. Teach it your taste (optional, once)

Give Claude links to two to four vlogs you wish you had cut: *"learn my style from these"*. It measures
how long shots are held, how often text appears, how loud the talking is, and writes notes. You can do
this later; without it Claude edits by general vlog craft.

What you decide is kept as rules (`roughcut taste show`). A rule can be one number or a range, and can
be for one way of editing only: *"talking 70 to 80 percent, in voiceover edits"* means an edit without
voiceover is not measured against it. Once a reference is measured, its downloaded video can be
deleted; the measurements, contact sheets and notes are what the style is built from.

## 2. Bring in the footage

Put everything from the trip in one folder: all cameras, the phone, and the recording from a separate
mic if you used one. RoughCut only reads your files. It never moves, renames or changes them.

> cut the footage in ~/Movies/Tokyo, about six minutes

```bash
roughcut new tokyo ~/Movies/Tokyo
roughcut ingest tokyo        # the long part: two hours of 4K take about ten minutes or more
roughcut pack tokyo
```

You can stop `ingest` with Ctrl-C and start it again; finished clips are kept. At the end it lists clips
it **skipped** and why. The usual one is a file cut off when the battery died.

Before a big ingest, one that writes 1 GB or more, RoughCut says how much it is about to write and what
that leaves free:

```
this ingest writes about 3.5 GB to the workspace's disk: 540p working copies of 240 clips (3.2 GB) and
sound for analysis (338 MB). Free now: 31.5 GB; after: about 28.0 GB.
```

If that would leave less than 10 GB free, it stops before anything is written and says how to go on:
free some space, add `--no-proxy` (no working copies), or add `--low-disk` (go ahead anyway). The size of
the working copies is an estimate, because they are encoded to a quality and not to a size: on the high
side at first, and from your own working copies once the workspace holds ten minutes of them. The 10 GB
is `min_free_gb` in `roughcut.toml`; 0 turns the stop off.

### Footage on an external drive

Leave it there. Point RoughCut at the folder on the drive, and it reads the files where they are:

```bash
roughcut new tokyo "/Volumes/T7/Tokyo 2026"
```

Nothing is copied to the computer's own disk. What RoughCut keeps in the workspace is its own work: the
transcripts, the measurements, and a small 540p working copy of each clip for contact sheets and previews
(about 2 % of the size of 4K camera files: 100 GB of footage is about 2 GB). `roughcut ingest tokyo
--no-proxy` leaves those working copies out; sheets and previews are then made from the drive and are
slower. The timeline you import into Resolve points at the files on the drive, so the drive has to be
connected for Resolve too.

When the drive is not connected, `status`, `check`, `build`, `ingest` and `broll` say so in one sentence
(`the drive “T7” is not connected: 212 of this project's 212 clips are on it`) and change nothing.
Connect it and run the command again: the analysis is still there, nothing is redone. Reading is fine
without the drive: `status`, `pack`, `scenes`, `words`, the storyboard and the script. Keep the drive's
name and the folder's place on it the same between sessions; a renamed drive is a different path.

`roughcut scenes tokyo` shows how the clips were grouped by time and place. Claude names the scenes from
signs and what people say. Tell it the ones it cannot know: *"scene 4 is teamLab"*.

## 3. The storyboard, and how you want it edited

Claude goes through all the footage first and shows a storyboard: the story in a sentence, the one
question the video answers, and one line per beat. This is the cheapest moment to change your mind.
With it come a few questions it cannot answer itself: with your voiceover or without, how long, anything
private that must go, name spellings, which music you own. Short answers are fine.

Say **"I'm feeling lazy"** and it asks nothing: it edits without a voiceover, takes every default, and
lists what it assumed at the top of `report.md` so one sentence from you can change it.

The storyboard is kept in `projects/tokyo/storyboard.json`: the story, the one question the video
answers, and the beats in order, each with what carries it (talking on camera, voiceover, text or
music). `roughcut storyboard tokyo` prints it as a short list, and
`roughcut storyboard tokyo --brief` prints it the way Claude shows it to you: no clip ids, no times.

A project is edited in one of two modes, with your voiceover or without, and you can change your mind:

```
roughcut mode tokyo                 # which mode, and which plans exist
roughcut mode tokyo no-voiceover    # switch; the voiceover plan is kept in plans/
```

Each mode has its own plan, so switching back brings the earlier edit back as it was, and that edit's
own last build is the current one again: nothing is rebuilt unless the plan changes. Your script and
recordings stay where they are. The storyboard is shared: Claude does not go through the footage again.
`roughcut status tokyo` says which edit the last build belongs to (`last build: v5 (no-voiceover)`).

`roughcut check tokyo` prints, under its `OK` line, where the time goes (talking, under the voiceover,
pictures, and each section) and how the length compares with the one the storyboard asks for.

### With your voiceover

Claude asks a few short questions about what the footage cannot show, then writes the script as numbered
lines in `projects/tokyo/script.md`. That file is yours: change any wording there and the next build
uses your words. `[BLANK: ...]` marks a fact only you know.

```
roughcut voiceover show tokyo       # every line, the seconds kept for it, blanks still open
roughcut build tokyo --scratch-voice
```

The first build keeps time for each line at 145 words a minute and sizes the pictures to it.
`--scratch-voice` has a computer voice read the lines in the preview so you can judge the timing; it is
never in the Resolve timeline. The build also writes `projects/tokyo/recording-page.html`: for each beat
the pictures, the numbered line, its target seconds and a note on tone, and a **script only** view to
read from while recording. It is one file, works offline and prints. After changing `script.md`, refresh
it with `roughcut voiceover page tokyo`.

Record however you like: one long take or many files, in any order. If a line goes wrong, say the whole
line again. Put the audio in `projects/tokyo/voiceover/` (RoughCut only reads that folder), then:

```
roughcut voiceover match tokyo      # finds each line; uses the last complete take
roughcut build tokyo                # a new version, re-timed to your reading
```

`match` lists what needs a look: lines that are **missing**, **uncertain** (used, but check them) or
**worded differently** (used as you said them, with the words you added, left out or swapped), ad-libs
kept with their line, and anything said that was not used: a whole sentence of your own is listed for
you to decide on. Numbers match however they are written ("three thousand", "3,000"). The last line
says how fast you really read; if that is far from 145 words a minute, set `voiceover_wpm` in
`roughcut.toml` so the next first pass keeps the right time. It writes `projects/tokyo/takes.json`. The build then re-times the pictures around your voice;
your voice is never stretched. Talking on camera and music sequences keep their length. The voice gets
its own audio track in Resolve, levelled like your dialogue, with camera sound and music lowered under
it. If the recording's peaks leave no room to bring it up to that level, `check` and the report say by
how much it falls short and what to do (a limiter in Resolve, or a little more distance from the mic). A line you never recorded is left out and the gap closes; Claude can turn it into a short text card
if the story needs it.

Every re-edit is a new version (`out/v2`, `v3`, …). **Changes you made in Resolve to an earlier version
are not in the new one.** Finish the voiceover before you polish in Resolve.

## 4. The build

Claude writes `plan.json`, checks it and builds. Every build is a new folder, `projects/tokyo/out/v1`,
`v2`, and so on. Nothing is overwritten.

| file | what for |
|---|---|
| `<title>.fcpxml` | the timeline for Resolve |
| `<title>_preview.mp4` | the edit as a small video. **Watch this first.** |
| `<title>_left_out.mp4` | everything that was not used, with clip number and time on screen |
| `<title>.srt` | captions, if you asked for them |
| `report.md` | what was cut, what to check, how to import |
| `chapters.txt` | chapters to paste into a YouTube description |

## 5. Look at the notes before Resolve

In `report.md`, in this order:

1. **Check these.** Problems the build could not solve. Read every line.
2. **Markers**, the lines that start with `REVIEW:`. Places where Claude or the program was not sure: a
   possible "um" it left in, a joke it was not sure about. Go to that time in the preview and decide. Then
   either say so (*"at 1:42, keep it"*, *"at 3:05, cut the um"*) or fix it yourself in Resolve. Nothing has
   to be answered: an ignored note changes nothing.
3. **Fillers removed.** The ones marked `no word` were cut by sound alone. If a laugh or a breath went
   missing, this is where to look.
4. **Pace.** Cuts a minute in the first 2 minutes, cuts a minute after that, and the longest stretch
   without talking, with where it is. If you taught it a taste, the style check below compares the same
   three numbers with your references.

**The left-out reel.** Play it at double speed, once. If something belongs in the vlog, read the clip and
time off the screen and say *"bring back C014 at 33 seconds"*.

## 6. Give notes

Talk in times of the preview or of Resolve:

> 3:12 is too long. Bring back the bit where Sam drops the boba. The title is too big.

Claude finds the clip behind each time, changes only that, and builds the next version. A note that sounds
like a habit (*"I never want text on the food"*) can become a rule: Claude asks before saving it, and
`roughcut taste show` lists what it has learned.

## 7. Into Resolve

Do this when the cut is right. Changes you make in Resolve do not flow back to RoughCut.

1. Make a **new, empty project**. The timeline takes its size and frame rate from the file.
2. **File → Import → Timeline…** and pick the `.fcpxml`. Keep *Automatically import source clips into
   media pool* ticked. The clips link to your original files.
3. Check three things: the first cut, a cut in the middle and the last cut against the preview. If one is
   off, tell Claude which and by how many frames.
4. Captions: **File → Import → Subtitle…**. Right-click the file in the Media Pool and choose *Insert
   Selected Subtitles to Timeline Using Timecode*.
5. Labels are clips on V2: move, trim or delete them. Music is on its own audio track.
6. Frame treatments, if the edit has any (report.md lists them): widescreen bars are a clip on V2 you can
   delete; a small picture on black is the clip's own Zoom; an upright clip with **blurred sides is a
   rendered clip** from `projects/<name>/frames/`, not your camera file. To change which part of the
   camera file it shows, ask Claude and rebuild.

What is left for you: colour, the mix (duck the music under talking), crossfades, and the joke only you
know how to time. [resolve-compatibility.md](resolve-compatibility.md) says what Resolve keeps and drops.

## 8. If the cuts feel wrong again and again

One bad cut is a note. The same kind of bad cut every time (it eats your breaths, it misses your ums) is
worth measuring, because a setting changed for one clip often makes others worse.

Put two or three clips on a timeline whole and mark what you hear: `um` on a filler, `dead` on dead air,
`cut` where a cut belongs, `keep` where nothing may go. Export the timeline as FCPXML and run
`roughcut eval tokyo labels.fcpxml`. It scores the program against your ear and remembers the score. After
a setting changes, run it again: `REGRESSION` means the change made a spot you marked worse. Resolve is
reported to leave markers out of its FCPXML export; if `eval` finds none, tell Claude the times instead.

## 9. Clean up

`roughcut clean --cache` shows what the cache holds. `roughcut clean` deletes rendered preview pieces.
Keep the cache while you are still editing the trip: the transcripts and proxies in it are what makes the
next build quick. Your footage is never part of a clean-up.

## When something goes wrong

| what you see | what to do |
|---|---|
| you forgot where you were | `roughcut status <project>`: what is done, what waits for you, what to run next |
| an error that ends with `Details: …/logs/….log` | that file has the whole story; give it to Claude |
| `No roughcut.toml found` | you are outside the workspace: `cd ~/Vlogs` |
| `skipped C007 …` | the file cannot be read. Try playing it; copy it from the card again |
| `was replaced on disk after it was analysed` | `roughcut ingest <project>` |
| `That would leave about … free, less than the 10 GB kept free` | free some space (`roughcut clean --cache` shows what the cache holds) and run `ingest` again; or `--no-proxy`; or `--low-disk` |
| `the drive “T7” is not connected` | connect the drive the footage is on and run the command again. Nothing was changed |
| *Media Offline* in Resolve | the footage was moved after the build, or its drive is not connected. Connect it, move it back, or relink by folder |
| labels in the wrong font | `roughcut doctor` lists the missing fonts; they are free |
| the picture in the preview looks washed out | HDR footage. The preview is not colour-managed; Resolve is |
