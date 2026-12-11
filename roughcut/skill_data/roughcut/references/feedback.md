# Applying feedback

The user watches the preview or the Resolve timeline and sends notes with times.

1. Collect every note from the message. For each time: `roughcut where <project> <time>`
   (accepts `3:12`, `192.5`, or Resolve timecode `00:03:12:05`; the build's timeline starts at 00:00:00:00).
   It prints the plan item, the source clip + second, the words, and any label on screen.
2. Translate notes to plan edits:
   - "too long here" -> shrink that item's in/out, or split it and drop the middle (say what you cut).
   - "cut this" -> remove or trim the item; if it was a teaser moment, find a replacement.
   - "bring back X" -> the left-out reel shows `C007 · 12.4s–20.1s`; add an item from that range.
   - "caption/label wrong" -> fix the text (check footage.md for the real words), or its anchor.
   - "flash / glitch at T" -> `roughcut frames <project> --at T` and look; usually an in/out near a
     camera cut (the build trims slivers; widen or move the range).
   - "music too loud" -> `gain_db` (music) or `volume_db` (clip).
3. `roughcut check`, `roughcut build`, `roughcut frames`, look at the sheets around every changed spot.
4. Reply with: the new version folder, one line per note saying what changed, and anything you
   couldn't do. Edits the user made inside Resolve are not in plan.json: if they edited the timeline
   by hand, ask before rebuilding, because a rebuild starts from the plan.
5. Lasting preferences ("always…", "never…", "I prefer…"): ask once, then `roughcut taste add`.
