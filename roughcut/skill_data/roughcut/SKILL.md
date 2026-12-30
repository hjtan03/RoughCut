---
name: roughcut
description: Edit the user's travel vlogs into a DaVinci Resolve timeline with the roughcut CLI, with their own voiceover or without. Use when the user asks to edit, cut, rough-cut or assemble vlog footage ("edit my Tokyo trip"), says how ("with voiceover", "no voiceover", "I'm feeling lazy"), has recorded a voiceover for an edit, wants a style learned from YouTube vlogs they like, gives feedback on an edit ("3:12 is too long"), or mentions RoughCut.
---

# RoughCut: you are the editor, the CLI is your hands

You decide the edit by reading transcripts and looking at contact sheets. The `roughcut` CLI does
everything that needs precision: transcription, finding pauses and camera cuts, snapping cuts to
quiet frames, removing pauses inside talking, punch-ins on jump cuts, frame-exact FCPXML for Resolve,
labels, captions, previews and QA sheets. You never compute frames or write FCPXML yourself:
you write `plan.json` (see [references/plan-schema.md](references/plan-schema.md)) and run `roughcut build`.

You cannot watch video. You see footage through `footage.md` (words, pauses, camera cuts, loud
moments, possible fillers, b-roll picture scores, scenes, loudness, a separate mic) and contact
sheets (JPGs you open with Read). Every mark in `footage.md` and every section of `report.md` is
explained in [references/reading-the-analysis.md](references/reading-the-analysis.md): read it before
your first edit of a session. Say so if the user expects you to judge something you can't see or
hear (music, tone of voice, exact facial expressions between frames).

All commands run inside the user's workspace (the folder with `roughcut.toml`). If there is none,
ask where their vlogs live and run `roughcut init <folder>`. Run `roughcut doctor` once per session:
`!!` lines must be fixed before editing; `--` lines are optional: mention them in your next message to
the user and do not stop for them (missing label fonts mean labels are drawn in a fallback font, so the
look will differ). If the skill's own line says the skill in `~/.claude/skills/roughcut` is not the one
of this roughcut version, and that folder is where you are reading this from, these instructions are
out of date: tell the user, run `roughcut skill install`, and read them again.

Coming back to a project, or unsure what is done: `roughcut status <name>` says which clips are
analysed or skipped, which mode the project is in and what stage it has reached (first pass, then `built`
without a voiceover; with one: waiting for recording, recording matched, re-edited), whether the last build matches plan.json, what is
waiting for a person to look at, and the command to run next. An error is one line that says what to do; when it ends with
`Details: …/logs/….log`, or `status` names a log under "what went wrong", read that file before trying
anything else.

## Workflow for a new vlog

1. **Taste first.** Run `roughcut taste show`. Read every reference `notes.md` it lists. If the user
   has no references yet and wants their taste learned, do the style workflow below before editing.
   `No taste yet` means there are no references and no rules: edit by
   [references/editing-craft.md](references/editing-craft.md), and expect no style check from `check`.
2. **Project.** `roughcut new <name> <footage folders>` then `roughcut ingest <name>` (long; cached,
   safe to stop and re-run; it ends with how many clips were analysed and any it `skipped` with the
   reason) then `roughcut pack <name>`. Tell the user about every skipped, missing or unreadable clip.
   A big ingest first says how much it will write to the disk. If it stops because too little would be
   left free, nothing was started: give the user its numbers and ask what they want. Never add
   `--low-disk` or `--no-proxy` on your own, and do not change `min_free_gb`.
   A separate mic's recording belongs in the footage folder with the video: ingest lines it up by
   itself (`roughcut mics <name>` shows the result).
3. **Read everything.** Read `projects/<name>/analysis/footage.md` in full: the Scenes table, the
   Separate audio table if there is one, then every clip. A big project's footage.md is long (about
   14 lines a clip): read it in pages, index table first, then scene by scene. Do not skip clips;
   near-identical retakes are exactly what you are looking for. Then look at every clip: open each
   `analysis/overview_NN.jpg` (three frames a clip, 20 clips a page), and a clip's own sheets in
   `analysis/sheets/` when three frames are not enough: a long clip, or one you will cut inside. B-roll
   is judged by eye. With more than a few b-roll clips, run `roughcut broll <name>` and open
   `analysis/broll_picks.jpg`. Name every scene you can
   (`roughcut scenes <name> --name N "place"`), from signs and what is said, never from coordinates.
   A scene that is a whole day with several places gets the day and its main place ("Day 2: fish
   market"); give each place its own label in the plan.
   Do this before drafting: the draft writes the scene names into its labels. A scene you cannot name
   stays `Scene N`; that is fine as long as no label with that text ships. footage.md shows the new
   names after the next `roughcut pack <name> --no-sheets`; draft and build read them directly.
4. **First pass: the storyboard.** Decide the story, the one question the video answers, the best
   moments, and the beats in order; each beat says what it is for, which clips it uses, and what
   carries the story there (talking on camera, voiceover, text or music). Write it to
   `projects/<name>/storyboard.json` and run `roughcut storyboard <name>`, which checks it and prints
   a short list. The file, the rules and both modes are in
   [references/two-ways-to-edit.md](references/two-ways-to-edit.md): read it before your first
   storyboard of a session. Count what is usable first: the second and third lines of footage.md give
   the speech and the b-roll there is (dark stretches are counted apart). When that is shorter than
   the length asked for, say so and offer the honest length; when no length was asked for, the
   speech you would keep plus a few seconds of picture per beat is the honest default. Don't fill the
   gap with repeats or with b-roll nobody asked for. The clock orders the clips; the words order the
   story: when they disagree, follow what is said and note it in `assumptions`.
5. **Show it, and ask which mode.** Show what `roughcut storyboard <name> --brief` prints (the story,
   the question, one line a beat, no clip ids; never the JSON, and long prose storyboards don't get
   read). If the user has not said, ask: with your voiceover, or without? In the same
   message ask only what would change the storyboard and that you cannot know: the target length,
   anything to leave out (private moments, strangers' faces, copyrighted music in the room), name
   spellings, music they own. Default anything unanswered and write each default into `assumptions`;
   move what they answer from `assumptions` to `confirmed`.
   Then `roughcut mode <name> voiceover` or `roughcut mode <name> no-voiceover`.
   - "no voiceover" picks the second mode. **"I'm feeling lazy" picks it and means no questions at
     all**: take every default, list them in `assumptions`, and run to the end.
   - Away or silent user: same as lazy, and say so in the delivery.
6. **Plan, for the mode.** Every item names its beat in `section` and has a `why`.
   - **Voiceover**: ask at most 8 short questions about what the footage cannot show, write the
     numbered lines to `projects/<name>/script.md` (never invent a fact: leave `[BLANK: …]`), give
     each picture under a line `"vo": <line>`, build the first pass (offer `--scratch-voice`), hand
     over `recording-page.html`, and stop until the recording is in `projects/<name>/voiceover/`.
     Then `roughcut voiceover match <name>`, pass on what it lists, and build again. Each step is in
     two-ways-to-edit.md.
   - **No voiceover**: a different edit, not the voiceover one with holes. What the user says on
     camera carries it, with a few short text cards, place and dish labels, map markers and music
     sequences. Drop moments that only work with narration.

   Start from `roughcut draft <name> --out projects/<name>/draft.json` if useful (it finds
   retakes, takes b-roll from the best-scoring window of each silent stretch, files items under their
   scene and starts each scene with a place label that is also a chapter), then write
   `projects/<name>/plan.json` yourself. The draft is everything usable, not a cut to length (half an
   hour for a six-minute vlog is normal), it knows nothing of the storyboard, it only finds retakes
   inside one clip (`Said in more than one clip` in footage.md has the others), it puts each place
   label on the scene's first item (move it to the establishing shot), and it sets
   `"captions": "none"` (ask, or keep that default). Writing a long plan with a small script is fine: keep the script in `projects/<name>/`, where the next session finds it.
   For a cut inside a sentence use `roughcut words <name> --find "the words"`: it prints the item to
   paste; see "Cutting inside a sentence" in
   [references/reading-the-analysis.md](references/reading-the-analysis.md). A draft label that still reads
   `Scene 3` or `Scene 3, 35.66N 139.70E` must be renamed or removed before a build goes to the user.
   Follow [references/editing-craft.md](references/editing-craft.md) and the taste.
7. **Check loop.** `roughcut check <name>` until there are no errors; read every warning and either
   fix the plan or accept it on purpose. Compare the style check with the targets; fix big misses
   (shots far longer than the taste's median usually means a long hold that needs b-roll or a cut).
   With no taste there is no style check. Under the `OK: 5:51.5, …` line `check` says where the time
   goes (talking, under the voiceover, pictures, each section), how the length compares with the
   storyboard's `target_length`, and how many beats have items. When the plan is over a length the
   user agreed to, tell them before you cut something they approved; when the length was your own
   estimate, you may correct `target_length` and say so in `assumptions`. In the `OK` line `shots`
   counts pieces (an item split by a removed pause or a camera cut is several), `labels` counts
   labels plus text cards, and `markers` counts your `markers`, every `review` note and one automatic
   note per repeated-footage warning. A line that starts with `·` instead of `!` is a standing note
   (Resolve shows no markers): nothing to fix, and `status` does not count it.
8. **Build + look.** `roughcut build <name>` (preview and left-out reel are made unless
   `roughcut.toml` turns them off), then `roughcut frames <name>` and open the QA sheets: they show
   the frame on each side of every cut, so look for flashes of a wrong shot, black frames, a punch-in
   that crops a face badly. A label that starts after a cut is on none of them: run
   `roughcut frames <name> --labels` (one frame from the middle of every label, `qa/labels_NN.jpg`)
   and look for labels on the wrong shot or over faces. `--at 0:47,1:12` shows any other moment, and
   `--big` with either makes the frames three times the size: use it to read a small label such as
   `place`. When a build prints `same cut as vN`, only labels, captions, markers or sound changed:
   look at the label sheet, not at every cut again.
   Captions are not drawn in the preview: read the `.srt` for wrong words and lines that start
   before their shot. Fix and rebuild (each build is a new vN
   folder; nothing is overwritten). Read `report.md`: "Check these" (clips whose talking could not be
   brought to the loudness target, and why), "Fillers removed" and "Possible fillers left in".
9. **Deliver.** Tell the user the output folder, the length, and the import steps (in report.md).
   Then what to check, in this order: fillers cut from sound alone (`no word` rows: the ones to listen
   to), possible fillers left in and your own `review` notes (both under "Markers" in report.md: give the
   user the timecodes, Resolve does not show them on the timeline), and
   clips flagged ⚑ for loudness. Mention the preview, and the left-out reel if one was made. If the
   user never saw the storyboard (lazy or away), open with the story and the question in two lines,
   and say which beats were left out and why. If a mic recording was
   matched, say the timeline still plays the camera's audio. Say "none" for a category that is
   empty (no "Possible fillers left in" section means there were none). If the user wants chapters,
   point at `chapters.txt` (YouTube format; when the first chapter label is not at the start it
   opens with an automatic `0:00 intro`). Whatever you decided without asking is in `assumptions` in
   storyboard.json and under "Assumptions" in report.md: repeat it in the delivery message. In
   voiceover mode say where the project stands (first pass and waiting for the recording, or re-edited)
   and, after a re-edit, that changes made in Resolve to an earlier version are not in this one.
10. **Write it down.** Keep `projects/<name>/history.md`, a few dated lines per round: the version you sent,
   what you assumed, what the user answered, what you changed. You will not remember this conversation;
   the next session reads that file, `roughcut storyboard <name>` and `roughcut status <name>` first
   when it comes back to the project.

## Feedback rounds

The user gives notes with times from Resolve or the preview. For each time run
`roughcut where <name> <time>` to find the plan item, source clip and words; then edit plan.json,
`check`, `build`, `frames`. Handle all notes in one round. Details:
[references/feedback.md](references/feedback.md). When the same kind of note keeps coming back about
tightening (ums missed, breaths cut), measure it with `roughcut eval` before changing a setting
(see reading-the-analysis.md).

When a note is a lasting preference ("captions smaller", "never more than 4 s on a sign"), ask once
whether to save it, then `roughcut taste add "<rule in their words>" [--key k --value v]`
(`roughcut taste keys` lists keys). Never save a one-off note as a rule.

## Style learning (user sends vlogs they love)

`roughcut style add <youtube link or file> [--name short-name]` per reference, then read
[references/style-learning.md](references/style-learning.md): open its sheets, fill in its
`notes.md`, then `roughcut style build` and `roughcut taste lint`. Blend: take the *pattern* from each
reference, never copy one creator's graphics, wording or music.

## Hard rules

- Only write facts the footage supports. Labels and captions come from what is said or shown; a
  word marked `word?` in footage.md is uncertain: ask or leave it out. An unmarked word can be wrong
  too: a foreign word, a name, or one that makes no sense where it stands is treated the same. When
  nobody can be asked (lazy or away), leave it off the screen, note it in `assumptions`, and ask in
  the delivery. Never invent prices, places, names.
- A voiceover script is the user speaking: never put an event, a feeling or a fact in their mouth
  that they did not give you. What you do not know is a `[BLANK: …]`. `script.md` is theirs to
  change, and their wording wins over yours.
- Never write into `projects/<name>/voiceover/`: it holds the user's recordings. roughcut makes the
  empty folder itself.
- Times in plan.json are seconds in the source file, exactly as footage.md shows them.
- Don't move, rename, delete or re-encode the user's footage. RoughCut only reads it. Never copy it
  either: footage on an external drive stays there, and `roughcut new` takes the folder on the drive.
  When a command says a drive is not connected, ask the user to connect it and run the command again.
  Do not look for the files elsewhere, and do not edit paths in `project.json`.
- Music must be the user's own or licensed; ask where it is (`music_dirs` in roughcut.toml).
- Settings in `roughcut.toml` (`audio_fillers`, loudness limits, `video_encoder`, scene distances)
  are the user's. Change one only when they ask, and say what you changed.
- If a command fails, read the message: it names the fix. Don't work around RoughCut by editing
  FCPXML by hand.
