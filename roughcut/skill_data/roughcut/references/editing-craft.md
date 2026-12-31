# Travel vlog editing craft

Defaults for when the taste says nothing. The user's taste (`roughcut taste show`, reference
notes) always wins over this file.

## Structure

1. **Teaser / cold open (10–25 s).** The best 6–15 moments of the episode, 1–2 s each, each one a
   complete reaction or line (not cut mid-word), ending on a beat. Tag items `"section": "teaser"`.
   Prefer moments with a spoken line, a laugh, or a big visual (view, food, crowd).
2. **Title / episode card** (2–4 s) over a calm establishing shot. Black beat (0.5–0.8 s) before it is
   common.
3. **Chapters by day or place**, each opening on an establishing shot with a place or day label.
4. **Body**: talking-to-camera intercut with b-roll. Reactions and friends' lines are the content;
   walking and waiting are not.
5. **Ending**: wind-down shots (evening, hotel, transit home), a short outro line, end card.

## Choosing moments

- Keep: first reactions ("oh my god"), verdicts ("8 out of 10"), jokes and the laugh after them,
  friends interacting, arrivals, the reveal of food/views, plans said out loud (they set up what
  comes next), honest moments.
- Cut: logistics ("where's the bus"), repeated descriptions, the second and third time the same
  thing is said, long walks (keep 2–6 s, or the line said while walking), filming the menu, people
  checking phones, strangers' faces up close, private conversations, anything the user flagged.
- Retakes: when a line is said twice, keep the cleaner, later one (`roughcut draft` finds them; check
  its `rejected` list). A false start right before the real line goes too.
- Every food/place mention should be visible: if they say "this tofu", show the tofu (b-roll right
  after, or the shot they're in).

## Pacing

- Talking: tightened automatically (pauses ≥ 0.45 s, um/uh, and `~ filler?` stretches the transcript
  has no word for). Break holds over ~6–8 s with a cut to
  b-roll, a punch-in, or a label. Jump cuts in one shot get alternating punch-ins automatically; on footage with writing at the edge (a screen recording, a burnt-in date) set `"punch": "none"`, because a punch-in crops it.
- B-roll: 1–3 s per shot in montages, 3–5 s for establishing/scenic shots. Match the taste's
  `pacing.median_shot`.
- Change rhythm: fast montage → slow scenic → talking. Don't run the whole vlog at one speed.
- A moment that needs silence (sunset, emotional beat): `"tighten": false` and let it breathe.

## Cut points

- `footage.md` lists each stretch nobody talks over as `b-roll a–b: best c–d · sharp · steady ·
  exposure · smooth · score` (0–100, higher is better). Start from the `best` window; pass over
  stretches with low `steady` (handheld shake) or low `sharp` unless the moment matters more than the
  picture. Scores compare well within a clip; across clips `sharp` depends on the subject, so still look.
- Cut b-roll on motion (mid-pan, someone moving through frame) or on a stable frame; avoid the
  first 0.3 s of a shot (shaky start).
- Use footage that starts/ends with a whip pan or a hand covering the lens as natural transitions:
  look at the sheet frames at the start and end of each shot.
- Over talking: cut to b-roll *while they keep talking* (J/L cut) is done in Resolve; in the plan,
  keep the talking item continuous and add b-roll as its own item only where the picture of the
  speaker adds nothing. Mention J/L-cut opportunities as markers.

## Text

- Place labels on the first establishing shot of a place, 2–3 s, never over a face.
- Day labels at chapter starts. Time labels ("11:40 pm") for night/day jumps.
- Captions: follow the taste (`captions.mode`). Quote only words that were actually said.
- A label must sit on a shot of the thing it names; check with `roughcut frames`.

## Sound

- Rooms with music playing (cafes, clubs, malls, concerts): `"volume_db": "mute"` on those items, or
  keep them very short; YouTube Content ID claims background songs.
- Talking is levelled for you: one gain per clip towards -16 LUFS. Don't set `volume_db` to even
  clips out. `talking -31 LUFS` in a clip's header means a very quiet recording that will be flagged
  in the report; prefer another take of the same line if there is one.
- A separate mic changes which audio the transcript was made from, and, for clips with talking where
  the mic was the cleaner one, which audio the edit plays. Plan the same way either way: times are
  always the clip's own.
- Music: one track per section (teaser, montage, day), from the user's licensed folder; changes on
  black beats or chapter starts. Never over an important line (put it after, or lower gain_db).

## QA before delivering

`roughcut frames` sheets: every cut shows the intended shot on both sides; no single-frame flashes;
labels readable and on the right shot; punch-ins don't cut off heads. `report.md`: no unexpected
warnings, length within the target, style check mostly ✓ (explain any misses to the user).
`report.md` → **Pace** gives three numbers: cuts a minute in the first 2 minutes (the opening), cuts
a minute after that (the body), and the longest stretch without talking, with its timecodes. An
opening slower than the body, or a quiet stretch the user did not ask for (a music sequence is one
on purpose), is worth a line to the user. References carry the same numbers (`roughcut style list`),
so the style check compares them; a reference whose captions could not be fetched has no quiet
stretch, and is left out of that target.

## Scenes and place names

`footage.md` has a Scenes table: clips grouped by when and where they were shot. Use scene
boundaries for chapters and place labels. A scene named `Scene N` or `Scene N, 35.66N 139.70E` has
no name yet: never ship that text in a label. Work out the place from the clips (signs, what is
said) or ask the user, then `roughcut scenes <project> --name N "the place"` and use that name.
The coordinates are for the user to recognise the spot; do not guess a place name from them.

A scene is a stretch of time, not a place: a morning of filming without a break can hold a station, a
market and a temple. Name it after the place you use from it. Chapters, `section`s and labels do not have to
match scenes: give each place its own, wherever its shots are.
