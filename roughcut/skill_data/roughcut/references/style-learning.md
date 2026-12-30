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

## Blend into taste

1. `roughcut style build`: weighted median of each metric across references -> targets.
   `roughcut style weight <name> 2` makes a favourite count double.
2. Write the shared and chosen patterns as rules with the user's OK, keyed where a key exists:
   - `roughcut taste add "captions: small lowercase, only lines worth reading" --key captions.mode --value spoken --source ref:<name>`
   - `roughcut taste add "place labels: serif italic, lower left, 2.5 s" --source ref:<name>`
   - label styles: `roughcut taste style place '{"font": "Playfair Display Italic", "size": 0.05, "pos": "bottom-left"}'`
     (the font must be installed; `roughcut doctor` lists missing ones).
3. Show the user the blended taste (`roughcut taste show`) in a few lines and ask what to change.
4. `roughcut taste lint` must be clean.

## Copying vs learning

Take timing, structure, density, positions and *kinds* of graphics. Don't copy a creator's exact
title wording, logo, signature graphic, catchphrases or music. Two references' ideas combined into
something the user's footage suggests is the target.
