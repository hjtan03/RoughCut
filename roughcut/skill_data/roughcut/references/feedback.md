# Applying feedback

The user watches the preview or the Resolve timeline and sends notes with times.

1. Collect every note from the message. For each time: `roughcut where <project> <time>`
   (accepts `3:12`, `192.5`, or Resolve timecode `00:03:12:05`; the build's timeline starts at 00:00:00:00;
   `3:12` is real seconds and a 29.97 timecode runs a little behind them, about 0.2 s by minute three).
   It prints the plan item, the source clip + second, the words, and any label on screen.
   Run `where` for **every** note before you edit anything: it reads the latest build, and after a
   rebuild the same time points somewhere else. A user's time is approximate: when it falls within a
   second or two of a cut, look at the item on the other side too and say which one you took it to be.
2. Translate notes to plan edits:
   - "too long here" -> shrink that item's in/out, or split it and drop the middle (say what you cut).
     "Cut it in half" does not say which half: keep the better-looking or better-sounding half and say which.
   - "cut this" -> remove or trim the item; if it was a teaser moment, find a replacement.
   - "bring back X" -> the left-out reel shows `C007 · 12.4s–20.1s`; add an item from that range.
   - "caption/label wrong" -> fix the text (check footage.md for the real words), or its anchor.
   - "flash / glitch at T" -> `roughcut frames <project> --at T` (any form `where` takes) and look; usually an in/out near a
     camera cut (the build trims slivers; widen or move the range).
   - "music too loud" -> `gain_db` (music) or `volume_db` (clip).
   - "this clip is quieter / louder than the rest" -> look at "Dialogue loudness" in report.md. A clip
     marked ⚑ could not reach the target (its own peak, or the gain limit); a `volume_db` on the item is
     added on top of the automatic gain, but going past the peak ceiling clips, so suggest a limiter in
     Resolve instead.
   - "it cut a word / a hum / my breath" -> find it in "Fillers removed" (source time and timecode).
     `(heard …, no word)` rows were cut from the sound alone. Put it back with `"tighten": false` on an
     item covering that range, or split the item so the range sits at an edge.
   - "there is still an um at T" -> `roughcut where`, then check "Possible fillers left in": if it is
     there, it was left on purpose (it sits inside a word); trim the item's in/out around it by hand.
   - "wrong place name / chapter" -> `roughcut scenes <project>` and `--name N "place"`, then fix the
     label text in the plan (labels already written do not follow a rename), and the `section` and
     `why` texts that carry the old name (they are the clip names in Resolve). "The second chapter"
     is ambiguous when `chapters.txt` opens with the automatic `0:00 intro`: say which one you changed.
3. `roughcut check`, `roughcut build`, `roughcut frames`, look at the sheets around every changed spot.
4. Reply with: the new version folder, one line per note saying what changed, and anything you
   couldn't do. Edits the user made inside Resolve are not in plan.json: if they edited the timeline
   by hand, ask before rebuilding, because a rebuild starts from the plan.
5. Add the round to `projects/<project>/history.md`: date, version, each note and what you did with it.
6. Lasting preferences ("always…", "never…", "I prefer…"): ask once, then `roughcut taste add`.
