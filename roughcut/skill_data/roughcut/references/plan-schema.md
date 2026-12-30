# plan.json reference

`projects/<name>/plan.json`. Unknown keys are errors (typos never pass silently). Numbers are
seconds. Items, labels, markers and music are numbered from 1 in messages and anchors.
Types are checked: a number in quotes (`"2.5"`), `"false"` in quotes, or a list where an object
belongs is a plan error that names the key. `null` on an optional key means "not set".

```json
{
  "schema": "roughcut.plan/1",
  "title": "Taipei Day 1",
  "timeline": {"fps": "29.97", "width": 1920, "height": 1080},
  "captions": "spoken",
  "items": [
    {"clip": "C014", "in": 83.4, "out": 86.1, "why": "teaser: 'this is the best tofu'", "section": "teaser"},
    {"black": 0.7, "why": "teaser -> title"},
    {"clip": "C002", "in": 12.0, "out": 31.5, "why": "intro to camera"},
    {"clip": "C003", "in": 4.2, "out": 6.8, "why": "market b-roll", "volume_db": "mute"},
    {"clip": "C002", "in": 40.1, "out": 52.0, "why": "reaction", "punch": 1.2, "review": "keep the long laugh?"}
  ],
  "labels": [
    {"text": "📍 raohe night market", "at": {"clip": "C003", "t": 4.6}, "dur": 2.5, "style": "place", "chapter": true},
    {"text": "day 1", "at": {"item": 3}, "dur": 1.5, "style": "day"},
    {"text": "8/10", "at": {"clip": "C002", "t": 44.2, "item": 5}, "dur": 1.5,
     "style": {"preset": "note", "color": "#FFE08A", "pos": "top-right"}}
  ],
  "markers": [{"at": {"clip": "C002", "t": 50.0}, "note": "add a map graphic here"}],
  "music": [{"file": "sunny-afternoon", "from": {"item": 3}, "to": {"item": 5}, "gain_db": -20}]
}
```

## items

A clip item: `clip`, `in`, `out` (source seconds), `why` (always write one: it becomes the clip name
in Resolve and the report). Optional:

| key | default | meaning |
|---|---|---|
| `tighten` | on if the range has speech (a range without speech is never trimmed) | remove pauses ≥ `min_pause` and "um/uh" inside the range (also ones the transcript missed, shown as `~ filler?` in footage.md); dead air before the first / after the last word. Laughs and loud reactions are kept. Set `false` to keep a range exactly (a moment that needs its silence). |
| `punch` | `"auto"` | `"auto"`: jump cuts inside talking alternate 100% / punch scale (taste `punch.scale`, default 1.12). A number (1.0–2.0) scales the whole item. `"none"`: never. |
| `volume_db` | unchanged | a dB change, or `"mute"` (copyrighted music in the room, wind). Clips with talking are already levelled to the dialogue target automatically; a dB change here is added on top of that. |
| `review` | | becomes a REVIEW note in report.md, with its timecode: anything you're unsure about. |
| `section` | | free label. `"teaser"` / `"intro"` / `"preview"` sections may repeat footage used later. |
| `allow_repeat` | false | allow reusing footage outside a teaser. |
| `snap` | true | snap in/out to the quietest nearby frame, never inside a word. `false` = exact times. |
| `frame` | full frame | another way to show the picture, see below: `"inset"`, `"bars"` or `"blur"`. |

### frame

| value | what you see | options | in Resolve |
|---|---|---|---|
| `"inset"` | the picture small, centred on black | `{"kind": "inset", "scale": 0.8, "border": 0}`: `scale` 0.2–0.95 of the frame; `border` a white line around it, 0–0.02 of the frame height (0.004 is a hairline) | the clip's own Zoom; the line is a clip on V2 |
| `"bars"` | black bars above and below | `{"kind": "bars", "ratio": 2.39}`: the shape of the picture left between them | one clip on V2 over each unbroken run of items with the same bars |
| `"blur"` | an upright clip in the middle, a blurred copy of itself filling the sides | none | **a rendered clip** in `projects/<name>/frames/`, used in place of the camera file |

- `inset` is for a picture that is a note beside the story: a phone screenshot, an old photo, a clip
  from another day. It sets the size, so it cannot be combined with a `punch` number.
- `bars` are for one sequence that should feel like cinema (usually with music, without talking), not
  for a whole video. Give every item of the sequence the same `frame`. A label shown during it is moved
  inside the picture by itself.
- `blur` is for upright phone clips; on a clip that already fills the frame it is left out with a
  warning. The rendered clip has about a second to spare at each end; to use another part of the
  camera file, change `in`/`out` and build again.
- Use them rarely and for a reason the viewer could name. Check `report.md` → "Frame treatments".

A black beat: `{"black": 0.7, "why": "..."}` (0–30 s).

What the build does for you (don't do it by hand): splits a range at camera cuts inside the file and
trims slivers of the neighbouring shot; moves an in/out point that falls inside a word to the gap
before/after it (with a warning); quantises everything to frames without drift.

## anchors (`at`, `from`, `to`)

- `{"clip": "C003", "t": 4.6}`: the frame where source time 4.6 s of C003 appears in the edit. Use
  this for anything tied to a moment or a word, so it moves with the edit. If C003 4.6 s is used twice
  (teaser + body), the first use wins; add `"item": n` to pick one. If the time falls inside a removed
  pause, it snaps to the next kept frame (≤1.5 s later); if it isn't in the edit, the check fails and
  lists the kept ranges.
- `{"item": 3, "offset": 0.5}`: 0.5 s after item 3 starts on the timeline.
- `{"tl": 30.0}`: absolute timeline seconds (avoid; breaks when the edit changes).

## labels

`text` (emoji ok), `at`, `dur` (default 2.5), `style`, `chapter` (true = YouTube chapter title).
Styles: presets `place`, `day`, `title`, `note`, `caption`, `time`, `reaction`, any style saved with
`roughcut taste style`, or an object `{"preset": "note", ...overrides}` with keys:
`font` (family name), `variation` ("Bold"), `size` (fraction of frame height), `color` (#RRGGBB or
#RRGGBBAA), `pos` (center, top, bottom, left, right, top-left, top-right, bottom-left, bottom-right),
`x`/`y` (0–1 centre position, overrides pos), `margin`, `shadow` (0–1), `stroke`, `stroke_color`,
`bg` (pill colour), `pad`, `radius`, `case` (lower/upper/title, or none = as you typed it), `align`, `line_spacing`,
`animation` (fade, type, pop, none), `fade` (s).
Labels become transparent ProRes clips on V2+ in Resolve (editable, movable).

| preset | where | size (of frame height) | look |
|---|---|---|---|
| `place` | bottom-left | 5% | serif italic, fades in |
| `day` | centre | 11% | rounded, typed on |
| `title` | centre | 9% | serif, fades in; keeps your capitals |
| `note` | top-left | 6.5% | handwriting, pops in |
| `caption` | bottom centre | 3.6% | small sans, fades in |
| `time` | top-right | 7% | condensed, typed on |
| `reaction` | centre | 10% | serif italic, pops in |

Every preset except `title` shows the text in **lower case** (`"Nakameguro"` is drawn `nakameguro`);
for a proper name the user wants capitalised use `{"preset": "place", "case": "title"}`. Labels may
overlap in time; each is drawn at its own position, so two that share a position (`day`, `title` and
`reaction` are all centred) sit on top of each other: stagger them or move one with `pos`. `place` is
small on a QA sheet: zoom in before judging it.

## captions

`"spoken"`: every spoken word (fillers dropped) as an .srt for Resolve's subtitle track, split into
balanced lines (`captions.max_words`). The words are the transcript's, mistakes included (`20 ,000`),
and there is no per-word correction: fix them in the .srt or in Resolve, and leave a `review` note.
`"none"` (what the draft writes). Or a list of hand-written lines
`[{"text": "we got lost again", "at": {...}, "dur": 2.0}]` (diary-style notes).

## markers / music

Markers: `{"at": anchor, "note": "..."}` (notes for the user, listed with their timecode under "Markers" in report.md; Resolve does
not show markers from an FCPXML).
Music: `file` (path, or part of a file name inside `music_dirs`), `from`/`to` anchors (`to` is where
it stops; default: end of the edit), `gain_db` (default -18), `file_in` (start offset in the song).
Music goes on its own audio track; ducking and the final mix happen in Resolve.

## other keys

`title`, `notes` (free text), `rejected` (list of what you or the draft left out and why, as
`{"clip", "in", "out", "reason"}`: ignored by the build and not checked, useful to the user),
`storyboard`, `style` (free-form notes, not read by the build). `timeline` may be left out: the frame
rate then follows the footage and the size comes from `roughcut.toml` (1920x1080 unless changed).
