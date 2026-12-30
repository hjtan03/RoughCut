# Learning a style from reference vlogs

The user sends links to vlogs they love. The goal is a taste that is *theirs*: a blend of patterns,
not a copy of anyone.

## Per reference

1. `roughcut style add "<link>" --name <short-name>` (needs yt-dlp; a downloaded file also works).
   It measures shot lengths, teaser pacing, opening pace (cuts a minute in the first 2 minutes) and
   body pace (after that), the longest stretch without talking (only when the video's captions could
   be fetched), punch-ins, black beats, loudness, talking share and how
   much of the quiet time has music, and makes contact sheets: `taste/refs/<name>/sheets/opening_*.jpg`
   (one frame per shot in the first 90 s) and `body_*.jpg` (every 6 s).
2. Open every sheet with Read. Fill in `taste/refs/<name>/notes.md`, concrete enough to rebuild:
   - opening: how long the teaser is, what is on screen (tags like "preview", a progress bar), the
     title card's typeface style (serif italic? rounded bold? handwritten?), colours, position;
   - captions: present or not; size relative to frame height (~3–5%); position; case; how many per
     minute; diary-style notes vs every spoken line;
   - labels: place/day/time labels: look, position, how long on screen;
   - graphics: stickers, memes, emoji, frames around shots, split screens;
   - transitions you can see (black beats, flashes, whip pans, crossfades) and roughly how often;
   - colour/look: warm/cool, contrast, saturation, film grain;
   - the 3 things that make it feel like itself.
   Never write what you can't see; you can't hear the music or SFX, so leave those to the metrics
   (`audio.music_bed`) and ask the user.
3. If two references disagree (one has captions everywhere, one none), note it; the user decides.
4. Once a reference is measured and its notes are written, its `video.*` file is no longer needed,
   and the user may ask to delete it to save space. Delete only that file. `metrics.json`, `sheets/`,
   `notes.md`, the captions (`*.vtt`) and `audio16k.wav` stay: the style is built from them, and
   running the same `style add` again then only fetches captions that were refused the first time.

## Blend into taste

1. `roughcut style build`: weighted median of each metric across references -> targets.
   `roughcut style weight <name> 2` makes a favourite count double. A reference whose captions could
   not be fetched is left out of the talking target only (read from the sound, music counts as
   talking); `style build` names those, and they count for everything else.
2. Write the shared and chosen patterns as rules with the user's OK, keyed where a key exists:
   - `roughcut taste add "captions: small lowercase, only lines worth reading" --key captions.mode --value spoken --source ref:<name>`
   - `roughcut taste add "place labels: serif italic, lower left, 2.5 s" --source ref:<name>`
   - a range instead of one number, for something an edit is measured on (`roughcut taste keys`):
     `roughcut taste add "opening: 25 to 30 cuts a minute" --key pacing.opening_cuts_per_min --range 25 30`.
     One number is checked loosely (a quarter under to a third over is fine); a range is taken at its
     word. Use a range when the user gives one.
   - a rule for one way of editing: `roughcut taste add "talking 70 to 80 percent" --key speech.share
     --range 70 80 --only voiceover`. A no-voiceover edit is then not checked against that key at all;
     `check` and report.md say so. Use it when the user says a target is for narrated edits: an edit
     carried by what is said on camera talks less, and that is not a fault.
   - When the user's numbers come from their own count of the references, compare the two counts on
     the same videos first (`roughcut style list`) and convert their numbers to RoughCut's scale
     before saving. Say what the conversion was.
   - label styles: `roughcut taste style place '{"font": "Playfair Display Italic", "size": 0.05, "pos": "bottom-left"}'`
     (the font must be installed; `roughcut doctor` lists missing ones).
3. Show the user the blended taste (`roughcut taste show`) in a few lines and ask what to change.
4. `roughcut taste lint` must be clean.

## Copying vs learning

Take timing, structure, density, positions and *kinds* of graphics. Don't copy a creator's exact
title wording, logo, signature graphic, catchphrases or music. Two references' ideas combined into
something the user's footage suggests is the target.
