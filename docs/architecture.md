# How RoughCut works inside

For someone about to change the code. What the commands do for a user is in the
[README](../README.md) and the [user guide](user-guide.md).

One rule explains most of the design: **a person or Claude decides what is in the edit, the program
does everything exact.** The decision is a file, `plan.json`. Nothing after it guesses, and nothing
before it cuts.

## From footage to timeline

```
footage/*.mp4 ──new──► project.json            which files, in what order, with ids C001, C002, …
      │
      └──ingest──► .cache/<file key>/          per clip, once:
                     proxy.mp4                   540p copy for fast seeking
                     audio16k.wav, audio.npz     sound, loudness per 10 ms, voice activity
                     transcript.json             words with times
                     shots.json, picture.npz     camera cuts inside the file
                     quality.npz                 sharpness, shake, exposure
                     analysis.json               the summary everything later reads
                          │
                          ├──pack───► analysis/footage.md + sheets/    what the editor reads
                          ├──draft──► plan.json (a first version)
                          │
plan.json ────────────────┴──build──► out/vN/   timeline, captions, preview, report
```

`check` is `build` up to the point where files would be written: the same code, the same warnings.

A build runs in this order:

1. `plan.py` reads `plan.json`, checks every type and key, and lists all problems at once.
2. `build.py` turns it into a `Timeline`: snaps edges to quiet frames, splits at camera cuts, removes
   pauses and fillers, chooses punch-ins, places labels, captions, music and markers. Positions are whole
   timeline frames from here on.
3. `overlays.py` renders labels to transparent ProRes files.
4. `fcpxml.py` writes the timeline as exact fractions of a second, then reads it back and checks it.
5. `deliver.py` writes captions and chapters and renders the preview and the left-out reel.
6. `report.py` writes `report.md`. `timeline.json` holds the same numbers for programs.

## Modules

| module | what it is for |
|---|---|
| **Exact core** (strictly typed) | |
| `timebase` | frame rates as fractions, frames ↔ seconds ↔ timecode, drop-frame |
| `plan` | the plan's format, every check on it, plain messages |
| `build` | plan → `Timeline` |
| `fcpxml` | `Timeline` → FCPXML 1.9, and the check that reads it back |
| `audio` | loudness per 10 ms, voice activity, steady voiced sounds ("ummm"), quietest frame |
| `analyze` | runs the stages for one clip and owns the cache folder of a clip |
| **Reading footage** | |
| `media` | every ffmpeg and ffprobe call for source files: probing, proxies, audio, frames |
| `shots` | camera cuts and flashes from tiny frames |
| `quality`, `broll` | picture scores, and the best stretch of each silent part |
| `transcribe` | the Whisper backends, sidecar transcripts, cleaning up and re-fitting word times |
| `loudness` | LUFS of the talking, true peak, the gain for a clip |
| `micsync` | lines a separate mic's file up with the clips |
| `scenes` | groups clips by time and place |
| `words` | word times, and the plan item for a phrase |
| **Editor's side** | |
| `pack` | `footage.md`, contact sheets and the overview pages |
| `storyboard` | `storyboard.json`: the story, the question and the beats, checked and printed |
| `mode` | with a voiceover or without: which plan is `plan.json`, and where the other one waits |
| `recording` | the user's voiceover recordings: transcribed once, each script line found in them, the last complete take chosen, `takes.json` |
| `voiceover` | `script.md` (the numbered lines), the time kept for each line, the arithmetic that sizes pictures to a line, the scratch voice for the preview, the recording page |
| `draft` | the first plan, without any AI |
| `style`, `metrics`, `taste` | what reference vlogs measure, how an edit compares, your rules |
| **Output** | |
| `overlays`, `fonts` | labels |
| `frames` | frame treatments: small on black, widescreen bars, blurred sides |
| `deliver` | captions, chapters, preview, left-out reel |
| `report` | `report.md` |
| `resolve` | warnings for what Resolve is reported to drop or misread |
| `selftest`, `evaluate` | the Resolve import check; scoring tightening against your ear |
| **Around it** | |
| `cli`, `pipeline` | commands, and the steps they share |
| `config`, `project` | the workspace, `roughcut.toml`, `project.json` |
| `runlog`, `status` | one log file per run and what reaches the terminal; where a project stands |
| `safety` | names and folders that come from a file never lead outside the workspace |
| `cachefile`, `cacheinfo` | safe writes, and what the cache holds |
| `doctor` | what is installed and what the settings will really use |

`skill_data/roughcut/` is the Claude Code skill that ships in the package: `SKILL.md` and its
`references/`. It is documentation for an editor who cannot see video, and it is tested like code.

## The cache

`.cache/` belongs to the workspace, not to a project: two projects using one clip share its analysis.
Deleting all of it loses time and nothing else.

**The key of a clip** is the first 16 hex digits of `sha1(path | size | modified time in seconds)`
(`project.source_key`). A file replaced on disk gets a new key and is analysed from scratch; its clip id
stays. A file that is moved or renamed is a new clip.

Each file in the folder says for itself what it was made with, so a run stopped at any point leaves
nothing that could be mistaken for finished work:

| file | made again when |
|---|---|
| `proxy.mp4` (height noted in `proxy.json`) | `proxy_height` changes |
| `audio16k.wav`, `audio.npz` | missing or damaged |
| `transcript.json` | transcriber, model, language or `keep_disfluencies` change; a sidecar file is added or edited; another mic becomes the better source |
| `shots.json`, `picture.npz` | `cut_threshold` or the clip's frame rate changes |
| `quality.npz` | the picture it was measured on changes (another proxy height) |
| `analysis.json` | any of the above is newer, or a measurement is missing |
| `ingest_error.txt` | written when a clip is skipped, removed when it works |

`mic-<16 hex>/` folders hold the same for separate audio files. `preview_segments/` and
`reel_segments/` hold rendered pieces, named by a hash of everything that shapes the picture and sound
(source file, times, zoom, gain, size, rate): change one item and only its piece renders again.
`roughcut clean` empties these two. `clean --all` also removes clip folders no project uses.

**Versions.** When a fix changes what is measured, a number goes up and old results are renewed at the
smallest possible cost:

| constant | what a higher number does |
|---|---|
| `analyze.ANALYSIS_VERSION` | clips must be ingested again; transcripts and proxies are kept |
| `transcribe.REFIT_VERSION` | word times are fitted to the sound again, without transcribing |
| `media.PROBE_VERSION` | files are read again with ffprobe on the next ingest |
| `quality.VERSION`, `micsync.MIC_VERSION` | picture scores / mic matches are measured again |
| `deliver.SEG_VERSION` | preview and reel pieces are rendered again |

## Exactness

- Rates are `Fraction`s. Seconds as floats never decide a position in the timeline: `build` rounds a
  source time to a frame once, and everything after counts frames.
- A piece's length comes from the difference of two rounded timeline positions, so rounding never adds up.
- Resolve finds media by timecode, so an asset's `start` is the file's own start timecode, in exact
  seconds. Drop-frame labels are converted to frame counts first.
- `fcpxml.verify` parses the written file and compares it with the `Timeline`. A difference is an error,
  not a warning.
- What Resolve does with the file is in [resolve-compatibility.md](resolve-compatibility.md).

## Settings

From `roughcut.toml`. Six of them can also be set by a taste rule, which wins: `min_pause`, `pause_keep`,
`punch_scale`, `captions_max_words`, `broll_max`, `loudness_target` (`taste.settings_for`). Anything that
decides what gets cut must read settings through that function.

"Takes effect" is the command that has to run after a change.

| setting | default | used by | what it does | takes effect |
|---|---|---|---|---|
| `timeline_fps` | `"auto"` | build | timeline frame rate; auto = the one most of the edit was shot at | build |
| `timeline_width`, `timeline_height` | 1920, 1080 | build | timeline size | build |
| `transcriber` | `"auto"` | transcribe | `mlx`, `faster-whisper`, `sidecar`, `none`, or auto | ingest |
| `whisper_model`, `whisper_language` | `large-v3-turbo`, detect | transcribe | which model; a language code such as `"en"` | ingest |
| `whisper_device`, `whisper_compute_type` | `"auto"`, `"int8"` | transcribe | faster-whisper only: where and how it computes | next new transcript |
| `keep_disfluencies` | true | transcribe | prompts Whisper to write "um" instead of tidying it away | ingest |
| `min_pause` | 0.45 s | build | shortest pause that is removed inside talking | build |
| `pause_keep` | 0.12 s | build | breath left on each side of a removed pause | build |
| `lead_in`, `tail_out` | 0.10, 0.18 s | build | room before the first and after the last word | build |
| `snap_window` | 0.30 s | build | how far an edge may move to a quieter frame | build |
| `min_piece` | 0.30 s | build | wordless pieces shorter than this are dropped | build |
| `min_shot` | 0.75 s | build | shorter shots get a warning | build |
| `sliver` | 0.20 s | build | leftovers of a neighbouring shot trimmed at a camera cut | build |
| `fillers` | um, uh, er, … | build, pack, draft | words that are always cut | build |
| `filler_min_confidence` | 0.50 | build | a less certain "um" needs a voice under it to be cut | build |
| `audio_fillers` | true | build, pack | also cut "ummm"s the transcript left out | build |
| `normalize_loudness` | true | build | one gain per clip so talking lands near the target | build |
| `loudness_target` | -16 LUFS | build | that target | build |
| `loudness_max_gain` | 12 dB | build | largest change up or down | build |
| `loudness_peak_ceiling` | -1 dBTP | build | a boost never takes the peak above this | build |
| `punch_scale` | 1.12 | build | zoom that hides jump cuts | build |
| `voiceover_wpm` | 145 | build, voiceover | reading speed that reserves time for a line not recorded yet | build |
| `voiceover_lead`, `voiceover_gap`, `voiceover_tail` | 0.30, 0.35, 0.40 s | build | picture before a line, pause between two lines, picture after the last | build |
| `voiceover_min_shot` | 1.2 s | build | a picture under a line is not trimmed shorter than this | build |
| `voiceover_duck_db`, `voiceover_music_db` | -15, -24 dB | build | camera sound under a line; music under a line when the plan gives it no `gain_db` | build |
| `retake_similarity`, `retake_window_s`, `retake_lookahead` | 0.82, 90 s, 6 | draft | when two lines count as takes of one | draft |
| `scene_gap_minutes`, `scene_distance_m` | 20, 400 | scenes | camera off this long, or moved this far, starts a new scene | pack, draft |
| `broll_min`, `broll_max` | 0.9, 3.5 s | broll, draft | length of a b-roll pick | draft, broll |
| `dark_luma` | 22 | broll, draft | darker shots are not offered | draft, broll |
| `cut_threshold` | 0.55 | shots | how different two frames must be to count as a camera cut | ingest |
| `sheet_columns`, `sheet_rows`, `sheet_thumb_width` | 6, 5, 320 | pack | contact sheet layout | pack |
| `proxy_height` | 540 | media | size of the working copies | ingest |
| `min_free_gb` | 10 | cacheinfo, cli | an ingest that writes 1 GB or more stops before it starts if it would leave less than this free; 0 = never | next ingest |
| `video_encoder` | `"auto"` | media, deliver | H.264 encoder for proxies, preview, reel | next new file |
| `ingest_workers`, `render_workers` | 0, 0 | pipeline, deliver | how much runs at once; 0 = decide from the machine | next run |
| `preview`, `cut_reel` | true, true | pipeline | render them on every build | build |
| `captions_max_words`, `captions_max_seconds` | 6, 2.6 s | build | size of a caption line | build |
| `music_dirs` | none | build | where a plan's `music` files are looked up | build |
| `mic_sync` | true | micsync | line separate audio files up with clips | ingest |
| `font_dirs` | none | fonts | more folders to look for label fonts in | build |

## Tests

`pytest -q` makes its own footage with ffmpeg and a speech synthesizer. The real-clip numbers quoted
in pull requests come from footage that is not in the repository. The suite pins behaviour a viewer would
notice (which frames are cut, which words survive); `tests/test_math_mutants.py` exists because changing
a `<` to a `<=` in the frame math once went unnoticed. CI runs it on Linux and macOS, plus ruff and mypy.
