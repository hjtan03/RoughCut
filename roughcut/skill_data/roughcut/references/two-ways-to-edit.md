# Two ways to edit: with the user's voiceover, or without

Every project gets one first pass, kept in `storyboard.json`. After that the user picks a mode, per
project, and can switch later without a second first pass. Each mode has its own plan.

| the user says | mode |
|---|---|
| "edit my Tokyo trip" | ask which, once the storyboard is written |
| "with voiceover", "I'll narrate it" | `voiceover` |
| "no voiceover", "without narration" | `no-voiceover` |
| "I'm feeling lazy" | `no-voiceover`, and **ask nothing at all** |

`roughcut mode <name> voiceover` (or `no-voiceover`) sets it. `roughcut mode <name>` shows which mode
is on and which plans exist. `roughcut status <name>` says where the project is: `first pass`,
`waiting for recording`, `recording added (not matched yet)`, `recording matched (not re-edited yet)`,
`re-edited`, and the command to run next.

## The first pass (both modes)

Go through all the footage (footage.md in full, the contact sheets), then decide, in this order:

1. **The story**, in one sentence.
2. **The one question the video answers.** The opening asks it, the ending answers it. If you cannot
   name one, the footage is a diary, not a story: say so, and pick the strongest thread.
3. **The best moments**: the handful the edit is built around.
4. **The beats**, in order. Each beat says what it is for, which clips it uses, and what carries the
   story there.

Write `projects/<name>/storyboard.json`:

```json
{
  "schema": "roughcut.storyboard/1",
  "story": "Three days in a city with no plan, told through what we ate.",
  "question": "Can you eat well without booking anything?",
  "target_length": 720,
  "assumptions": ["Target length 12 minutes: nobody said."],
  "confirmed": ["No music: you said so."],
  "moments": [{"clip": "C014", "in": 83.4, "out": 86.1, "note": "the best tofu ever"}],
  "beats": [
    {"id": "hook", "for": "why this trip, and the question",
     "clips": [{"clip": "C014", "in": 83.4, "out": 86.1}, "C002"],
     "carrier": "voiceover", "without_voiceover": "text"},
    {"id": "arrival", "for": "first words on camera", "clips": ["C001"], "carrier": "talk"},
    {"id": "history", "for": "why the market exists", "clips": ["C020"],
     "carrier": "voiceover", "without_voiceover": "drop"},
    {"id": "night", "for": "the city after dark", "clips": ["C031", "C033"], "carrier": "music"}
  ]
}
```

- `carrier`: what tells the story in this beat. `talk` (the user talking on camera), `voiceover`,
  `text` (cards and labels), `music` (a sequence with no talking).
- `without_voiceover` is required on every `voiceover` beat: what the beat becomes in the edit with no
  narration. `talk`, `text` or `music` if the beat still makes sense that way; `drop` if it only works
  with someone explaining it. Decide this now, while the footage is in your head: it is what lets the
  user change mode later without you reading everything again.
- `id` is short and plain (`hook`, `leg-2`). Plan items name their beat in `section`, script headings
  use it, and `check` says which beats have no item. An opening that flashes moments shown again later
  is called `teaser`, `hook`, `intro` or `preview`: only those sections may repeat footage.
- `clips`: a clip id, or `{"clip", "in", "out"}` in source seconds. A clip named whole is footage to
  choose from, not the beat's length; the printed list says so.
- `assumptions`: every decision you took without asking. They are printed in report.md.
- `confirmed`: what the user answered. When they answer a question, move the line here from
  `assumptions`; report.md prints it under "What you told me".
- `target_length` in seconds.

`roughcut storyboard <name>` checks the file and prints it as a short list with its clips, for you.
`roughcut storyboard <name> --brief` prints it for the user: no clip ids, no times. Show them that,
not the JSON, and ask which mode if they have not said. Change the storyboard on their answer; it is
the cheapest moment to change the story.

You write the first pass before you know the mode, so mark `voiceover` on every beat a voice *could*
carry: a stretch of pictures with nobody talking that needs explaining. `without_voiceover` already
says what it becomes in the other mode. If the user then picks voiceover and few beats have that
carrier, go through the storyboard once more: every stretch of pictures with nobody talking is a
candidate. Keep on-camera talking wherever it is the moment itself; a voiceover does not replace it.

## Voiceover mode

The voice tells the story; pictures play under it; the user's on-camera moments and music sequences
break it up.

**1. Ask first, at most 8 short questions**, in one message, numbered. Only about what the footage
cannot show: what went wrong, what they were thinking, what things cost, what was funny, what happened
between clips, how it ended. A question the footage answers is a wasted question. If the user is away,
skip the questions and leave blanks. Ask about the scratch voice (step 3) in this same message, so
the first build does not need a second stop.

**2. Write `projects/<name>/script.md`.** One numbered line per sentence or two; a `## <beat id>`
heading per beat; only beats whose carrier is `voiceover` get lines.

```markdown
## hook

1. I landed with no plan and one address.
2. The address was wrong.

## history

3. The market has been here since [BLANK: when did it open?].
```

- **Never invent** an event, a feeling, a price, a name or a date. If a line needs something you do
  not know, write the line and leave `[BLANK: the question]` where the fact goes. A blank is listed by
  `check`, `status` and the recording page until the user fills it in.
- Write the way the user talks. Read how they speak in footage.md (their words, their rhythm, the
  phrases they repeat) and write lines they could have said. Follow their voiceover rules in
  `roughcut taste show`; without any: one idea per sentence, short sentences, say what the picture
  cannot show, never describe what is on screen, write for the ear (read each line aloud in your head).
- Number every line. Numbers tie a line to its pictures: when you rewrite, keep the number; when you add
  a line later, give it a new number (they need not be in order) rather than renumbering.
- `script.md` belongs to the user. They may change any wording there; never overwrite their edits,
  and read the file again before every build.

`roughcut voiceover show <name>` lists every line with the seconds kept for it (145 words a minute),
open blanks, and lines with no pictures. Compare the total with the target length.

**3. Plan, then build the first pass.** In plan.json give each picture under a line `"vo": <line>` (see
"voiceover" in [plan-schema.md](plan-schema.md)). The build sizes those pictures to the line, so choose
them for what they show and let it handle their length. Give each line more footage than it needs: two
or three shots for a long line. `tone` for a line that needs it (`"voiceover": [{"line": 3, "tone":
"dry"}]`) goes on the recording page.

Offer the scratch voice: "Want a computer voice reading your lines in the preview, so you can judge the
timing? It is in the preview only." If they say yes, or are away: `roughcut build <name>
--scratch-voice`. Otherwise `roughcut build <name>`. It needs macOS `say`.

A warning `voiceover line 7 needs 6.2 s of picture … 1.4 s is left as a gap` means there is not enough
b-roll under that line. Tell the user, and fix it: add an item with the same `vo` from the footage the
warning names, widen `room`, or propose a shorter line. Never leave a gap unmentioned.

**4. Hand over the recording page.** The build writes `projects/<name>/recording-page.html`: for each
beat the pictures, the numbered line, its target seconds and the tone, with a "script only" view to read
from. Tell the user: watch the preview, open the page, record (one long take or many files, any order;
if a line goes wrong, say the whole line again), and put the audio in `projects/<name>/voiceover/`.
Then stop. This is a handover: do not keep editing while they record.

**5. When the recording is there**: `roughcut voiceover match <name>`. It prints what it found. Pass on,
in this order: lines that are **missing**, lines that are **uncertain** (used, but they must check them),
lines **worded differently** (used as said), and anything said but not used. Do not decide silently
that an uncertain take is fine.

**6. Re-edit**: `roughcut build <name>`. The pictures are re-timed around the reading; the voice is
never stretched. Before you build, tell the user plainly: **this is a new version (`out/vN`), and
changes they made in Resolve to an earlier version are not in it.** If they have already worked on the
old one in Resolve, ask whether to go on.

**7. Lines never recorded.** After a match, a line nobody read is left out with its pictures and the
gap closes. Look at each one: if the beat still makes sense, leave it. If the story needs the point,
turn it into a short text card (`{"line": 9, "use": "card", "card": "…"}` under `"voiceover"`, twelve
words at most) and build again. Say which you did for each line.

After the re-edit the voice is on its own audio track in the Resolve timeline, levelled to the dialogue
target, with camera sound and music lowered under it; it is in the preview and the captions, and it
counts as talking in the style check.

## No-voiceover mode

This is a different edit, not the voiceover edit with holes in it. Nobody explains anything, so the
story has to be carried by:

- **what the user says on camera**: the spine. Build each beat around a line they actually said;
- **short text cards** (`{"card": "Day two. I overslept."}`) for the few things nobody says and the
  story needs. Twelve words at most, and few: about one a minute is already a lot;
- **place and dish labels**, as in any edit;
- **map markers**: a `markers` note such as `MAP: Shibuya → Nakameguro` where a map would help; the
  user adds the map in Resolve;
- **music sequences**: beats with no talking at all.

Take the beats as `roughcut storyboard <name>` lists them for this mode: a `voiceover` beat becomes
what its `without_voiceover` says, and `drop` beats are gone. Then choose moments that make sense with
no narration. A shot that only meant something because a line explained it goes; a moment where the
user reacts out loud stays. If the edit comes out shorter than the voiceover version would be, that is
correct: say the honest length.

**"I'm feeling lazy" means no questions.** Not which mode, not the target length, not name spellings.
Take the defaults (the taste's length or the usable length, captions as the taste says, no music
unless `music_dirs` has some), write every decision you took into `assumptions` in storyboard.json,
and run the whole thing: storyboard, plan, check, build, frames. `report.md` lists the assumptions
under "Assumptions"; repeat them in your delivery message so one answer can change them.

## Switching later

`roughcut mode <name> no-voiceover` parks the voiceover plan in `plans/voiceover.json` and brings the
other mode's plan back if there is one; `script.md`, the recordings and `takes.json` stay where they
are. Then write (or reuse) that mode's plan **from the storyboard**: do not read all the footage
again. Switching back restores the earlier plan exactly.
