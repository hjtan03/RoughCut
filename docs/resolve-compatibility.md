# What DaVinci Resolve does with our FCPXML

Researched on 28 December 2026, when DaVinci Resolve 21.2.2 was current, from Blackmagic's and Apple's
documentation and from other people's published import tests, most of them on Resolve 21.1 to 21.2.1,
several on the free edition. On 30 December 2026 one RoughCut timeline was imported into Resolve 21 and
gone through cut by cut ("What we imported", below). How sure each line is:

- **seen**: in that import of ours. One timeline, one Resolve version, one camera
- **official**: Blackmagic or Apple documentation
- **reliable**: several independent people or vendors saw the same
- **one report**: a single test
- **unknown**: nothing found; the experiment that would settle it is given (E1 to E14, at the end)

Blackmagic's forum could not be read directly, so its threads are not used as evidence on their own.

## The short version

| we write | Resolve | how sure | risk |
|---|---|---|---|
| FCPXML 1.9, one file | imports, free edition included | **seen**; reliable [R1, R2, R3, R9] | none |
| links to media by absolute path | link without asking, also from a folder with an accent, Japanese and an emoji in its name | **seen**; reliable [R3, R9] | none |
| each file's own start timecode | needed, or clips come in offline. A 59.94 fps DJI clip with drop-frame timecode: Start TC as in the file, first frame exact | **seen** for that camera; reliable [R4, R14, R15, R16] | low: other cameras, see "Timecode" |
| cuts, clip and timeline rate of one family (29.97/59.94, 25/50, 30/60) | exact to the frame | **seen** (59.94 on 59.94); one report each [R3, R11b] | none |
| cuts, a whole-rate clip on a 1001-type timeline (30 on 59.94) | exact to the frame, 10 s and 500 s into the clip | **seen** | none |
| cuts, **29.97-type clips on a 30-type timeline** | in points may be counted at the wrong rate | one report [R14], plus Apple's rate table; not tried by us | **high if it happens** (E1) |
| variable-frame-rate phone clips | unknown | unknown | medium (E3) |
| punch-in as `adjust-transform scale` | Zoom, same value | official [M21 p.482], one report [R3]; the picture was zoomed in ours, the value not read yet | none |
| small picture on black (`frame: inset`) as `adjust-transform scale` below 1 | Zoom 0.600 for 0.6, black around it | **seen**; official for scale [M21 p.482] | none |
| widescreen bars, and the line around an inset, as transparent clips on lane 1 | a clip on V2, like a label | **seen**; reliable [R1, R2, R4] | none |
| blurred sides for upright clips (`frame: blur`) | **not written as an effect**: rendered to a new clip, which plays as one | **seen**; see "Frame treatments" | none for the picture; the clip is no longer the camera file |
| gain and mute as `adjust-volume` | kept: -13.3 dB written, -13.3 dB in the Inspector | **seen**; reliable [R1, R5, R11] | none |
| black as `gap` | black, right place | **seen**; reliable [R1, R10, R11] | none |
| labels on lane 1 and up | tracks V2 and up, right frames | **seen** over a clip (a three-line label); reliable [R1, R2, R4] | none over a clip, low over black (E5) |
| label transparency (ProRes 4444) | on by default | **seen** over a picture; official [M21 p.486], one report [R3] | low: edges were not looked at (E6) |
| music on lane -1 | its own audio track; the number may differ | reliable [R1, R8]; not in our import | none |
| voiceover on lane -2 | plays under the right clip, with the camera's sound lowered under it; written the same way as music (audio-only clip, starts at 0, no timecode) | **seen**; which track it got was not noted | low: the track number |
| a separate mic's recording on lane -3, the camera clip at -96 dB | written the same way as the voiceover, except that it starts partway into the audio file | the voiceover's way of writing is **seen**; a clip that starts partway in is not, and lip sync has not been watched | low: watch the lips on the first one. Held back for audio files with a recorder's start time, see "Timecode" |
| **markers (REVIEW notes)** | **dropped**: the Markers index was empty | **seen**; reliable, strong | low: they are written as a marker EDL too, see "Markers" |
| timeline start at 0 | shown as 00:00:00:00 | **seen**; older reports of 01:00:00:00 | none in Resolve 21 |
| captions as a separate .srt | works, but dropping it puts the *first caption* where you drop it | official [M21 p.1271]; not in our import | high if dropped at the start |
| clip names such as `C001 - why` | may show the file name instead | unknown | low (E8) |

## What we imported

30 December 2026, DaVinci Resolve 21, a new empty project. One timeline of 19 seconds at 59.94 fps, built by
RoughCut 2.3.0: a 4K 59.94 fps DJI clip (drop-frame timecode, counted at 30 a second in the file), a generated
30.000 fps clip in which every frame shows its own number, an upright clip, and a computer voice in place of a
recording. The media of the two generated clips sat in a folder named with an accent, Japanese and an emoji.

| checked | written | in Resolve |
|---|---|---|
| timeline start | 0 | 00:00:00:00 |
| the DJI clip in the media pool | start from its timecode `19:06:06;16` | that Start TC |
| first cut | frame 208 of the DJI clip | that frame |
| 30 fps clip, 10 s in | frame 300 | 00300 |
| 30 fps clip, 500 s in | frame 15000 | 15000 (14985 or 15015 would have been a rate mistake) |
| black | a 1 s gap | black, silent |
| voice | audio-only clip on lane -2, camera clip at -13.3 dB | the voice, the camera much quieter under it, -13.3 dB on the clip |
| small framed picture | scale 0.6, a line as a clip on lane 1 | Zoom 0.600, black around, the line on V2 |
| widescreen bars | a transparent clip on lane 1 | a clip on V2; disabling it brings the full picture back |
| blurred sides | a rendered clip, in from its frame 60 | that picture, 00060 |
| dish label | a three-line label on lane 1, 15 frames into a punch-in | on V2 at that frame, as in the preview |
| end of the timeline | 1129 frames | 00:00:18:49, nothing offline |
| a marker | `<marker>` on the last clip | Markers index empty |

Not read: the Zoom value of the punch-in (the label above it was selected), which audio track the voice landed
on, and what the clips are called on the timeline.

## Lanes and connected clips

Several tracks are supported (official [M21 p.482]). Positive lanes become V2 and up. An audio-only clip on
a negative lane gets its own audio track; the same with a picture would land on V1 and push the edit up [R1].
Secondary storylines become compound clips, and `srcEnable` is ignored, so a "video only" clip still brings
its sound [R1, R4]. We write neither.

## Markers

Six independent tests on 21.1 to 21.2 found no marker after an import, one of them in nine variants of the
file [R1, R2, R4, R6, R9, R11], and so did ours: the Markers index was empty. A general guide says otherwise
without a test [V5]. The manual's table of what FCPXML brings along has no row for markers [M21 p.482].

What does work, by several reports [V4, V5, V6, V7] and one test on 21.2.0.6 [R9b]: a marker EDL, imported by
right-clicking the timeline in the Media Pool, *Timelines > Import > Timeline Markers from EDL*. Its timecodes
have to include the timeline's start, which was 00:00:00:00 in our import.

So every build with notes writes `<title>_markers.edl` beside the FCPXML: one event a note, non-drop timecode at
the timeline's rate counted from 00:00:00:00, the note as the marker's text, REVIEW notes red, repeated footage
yellow, the plan's own markers blue. The layout is the one in [R9b], which imported on 21.2.0.6 at 30 fps. **Not
seen by us yet**: the import itself, frame digits above 29 on a 50 or 60 fps timeline, and text that is not ASCII.

**The other direction.** Resolve also leaves markers out of the FCPXML it *exports* [R6, R7a], and its export is
a folder with an `Info.fcpxml` in it [R7a, R7b]. So `roughcut eval`, which reads your markers from an exported
timeline, probably cannot be fed from Resolve (E11). Resolve's own way out is *Timeline Markers to EDL*
(official [M21 p.1048]), which has the timecodes but not the clips.

## Volume, scale, titles, generators, compound clips

- A fixed clip volume arrives as written: -6 dB came back as -6 dB and -96 dB as silence [R1, R5].
- Audio transitions are not imported (official [M21 p.482]). We write none.
- Position, scale, rotation and opacity are (official [M21 p.482-484]).
- We leave the fit to Resolve: its default is "Scale entire image to fit". A project set to "Center crop with no
  resizing" shows every 4K clip in an HD timeline zoomed in (official [M21 p.301-302]).
- Titles arrive as basic text with some of their formatting (official [M21 p.487]); people saw wrong sizes and
  positions [R3, R10]. A solid-colour generator turned black in one test [R10]. This is why RoughCut renders labels to
  video and uses gaps for black.
- Compound, multicam and synchronized clips arrive as compound clips (official [M21 p.485]). Not written.

## Frame treatments

- **Small on black.** Scale is one of the things FCPXML brings along (official [M21 p.482-484]), and it is the
  value a punch-in already uses. Below 1 nobody we read has reported, so E12 checks it. Nothing is under the clip,
  so what shows around it is the timeline's black.
- **Widescreen bars** and the **line around an inset** are transparent ProRes 4444 clips on V2, the same kind of
  file and the same place as labels. In Resolve you could use *Timeline → Output Blanking* instead: delete the bars
  clip and set it there.
- **Blurred sides.** FCPXML describes an effect by naming a Final Cut effect, and nothing we found says Resolve
  rebuilds any of them; the manual's list of what comes along has transforms, not effects [M21 p.482]. So RoughCut
  renders the picture: ProRes 422 LT at the timeline's size and rate, the clip's own sound, about a second of spare
  footage at each end where the camera file has it. The clip sits in `projects/<name>/frames/` and has no timecode.
  **What you give up:** it is a finished picture. You can trim it, and extend it by that second; for another part
  of the camera file, or a different look, change the plan and build again. Colour work on it grades the blur too.

## Frame rates

Inside one family everything is exact. Between a 1001-type rate and a whole one (29.97 on 30, 59.94 on 60, 23.976 on
24 and the reverse) one careful test found that Resolve turns source times into frames at the *rounded* rate [R14].
Apple's own rules pair those rates the same way ([conform-rate]). Every cut would then be 0.1 % of its source time late:

| clip | how far off |
|---|---|
| no timecode, cut at 0:30 | about 1 frame |
| no timecode, cut at 5:00 | about 9 frames |
| time-of-day timecode 14:00:00:00 | about 50 s, or offline |

**What we saw** is the other direction: a 30.000 fps clip on a 59.94 timeline was exact, 10 s and 500 s into the clip.
There the rounded rate is the clip's own, so this says nothing about a 29.97 clip on a 30 timeline. RoughCut used to
warn about both directions and now warns about the 1001-type clip on a whole-rate timeline only.

`timeline_fps = "auto"` picks the rate most of the edit was shot at, so this only touches the odd clip from another
camera. Apple's rules also speed 23.976 and 24 fps up by 4 % on a 25 fps timeline; whether Resolve does is unknown.

## Timecode

- Drop-frame only changes the label. What matters is turning the label into a frame count, which RoughCut does. A
  drop-frame clip on a drop-frame timeline is exact [R1, R3, R11]. Our timelines are non-drop, so on a 29.97 timeline the
  display runs 3.6 s an hour behind the clock.
- One rule decides whether a clip's timecode is drop-frame, for the frame count and for what the file calls the clip
  (`tcFormat`): `;`, `,` or `.` before the frames, on a 29.97 or 59.94 clip. The two used to be decided separately, so a
  clip written `01:00:00,00` was counted drop-frame and called non-drop, and a `;` on a whole-rate clip the other way
  round. The `;` case on 59.94 is the one **seen** (the DJI clip); the others follow the same rule and have not been imported.
- Field recorders write a start time into WAV files that ffprobe does not show as timecode. Resolve uses it, and a
  file declared as starting at 0 came in offline [R15]. RoughCut declares music as starting at 0, and warns about music
  that has such a time. A separate mic's file with one is kept out of the timeline (the camera's sound plays, and the report
  says why): to write it we need the Start TC Resolve shows for such a file, which nobody has read off yet.
- Sony XAVC files flagged as non-drop linked only when read as drop-frame [R15].
- 50 and 60 fps cameras count timecode at 25 or 30. Old ffmpeg versions halved it (fixed in 2021 [F1]). **Seen** on a
  59.94 fps DJI clip: Resolve's Start TC had the frame digits ffprobe gives (`19:06:06;16`), and the first cut was on
  the frame RoughCut asked for. Other 50 and 60 fps cameras have not been tried.

## Two files with one name

Resolve linked the wrong file when two in different folders had the same name, in several reports on older versions.
None was found for 21.x.

## Captions

Import the .srt, then right-click it in the Media Pool and choose *Insert Selected Subtitles to Timeline Using
Timecode* (official [M21 p.1271], used on 21.2.1 free [R10]). It follows the timeline's timecode, and our .srt counts from 0, so the
timeline has to start at 00:00:00:00, which it did in our import. The captions themselves were not in it. Dragging puts the first caption where you drop it.

## Import dialog

New, empty project first: the timeline's frame rate is locked once a project has media (official [M21 p.522-524]). *Use sizing
information* carries the punch-ins and is on by default in 21.1 [R3].

## Experiments that would settle the unknowns

About two minutes each, in a new empty project. Five are settled by our import; the rest are open.

| | do | look for | result |
|---|---|---|---|
| E1 | a 10-minute 29.97 clip with burnt-in frame numbers on a 30 timeline, cuts at source frames 300 and 15000 | 15015 instead of 15000 = counted at the rounded rate | open. The other direction (30 on 59.94) was exact |
| E2 | import a timeline | the start timecode offered in the dialog, and the timecode of the first frame | **00:00:00:00** |
| E3 | a cut near the end of a long phone clip | the same frame as in the preview | open |
| E4 | a 59.94 clip whose timecode does not end in `:00` | Start TC in the Media Pool against ffprobe | **the same** (DJI) |
| E5 | a label that starts on black | it is on V2, at the right frame | open |
| E6 | a label with a soft shadow over something white | a dark or bright rim | open |
| E7 | footage in a folder with an accent and an emoji in its name | it links | **it links** |
| E8 | any import | `C001 - why` or the file name on the clips | open |
| E9 | import a timeline with a marker, open the Markers index | empty is what we expect | **empty** |
| E10 | the .srt, "Using Timecode", with the timeline at 0 h and at 1 h | captions on time | open |
| E11 | add a marker, export FCPXML, search the file for `<marker` | none is what we expect | open |
| E12 | a plan with one `"frame": "inset"` item | the scale as Zoom on the clip in the Inspector, black around the picture | **Zoom 0.600 for 0.6, black around** |
| E13 | a build with a separate mic: play the first `mic · …` clip | the lips and the voice together; the camera clip under it at -96 dB | open |
| E14 | drop a field recorder's WAV (one with a start time) into the Media Pool | its Start TC, against the time of day it was recorded | open. Until then such a mic stays out of the timeline |

## Sources

Official

- [M21] DaVinci Resolve 21 Reference Manual, July 2026: <https://documents.blackmagicdesign.com/UserManuals/DaVinci_Resolve_21_Reference_Manual.pdf>
- [conform-rate] Apple: <https://developer.apple.com/documentation/professional-video-applications/conform-rate>

Tests by others

- [R1] ReCut, 21.1.0 free, Mac: <https://github.com/jelloshooter848/ReCut/pull/83>
- [R2] Takehound, 21.1 free, Mac: <https://takehound.com/help/open-in-resolve-or-final-cut>
- [R3] AI-Video-Editor, 21.1 free, Windows: <https://github.com/Reecus/AI-Video-Editor/blob/HEAD/docs/resolve_notes.md>
- [R4] ai-agent-resolve, Studio 21.1: <https://github.com/awtprod/ai-agent-resolve/pull/13>
- [R5] splice-video-editor, Studio 21.1, same author as R4: <https://github.com/awtprod/splice-video-editor/pull/4>
- [R6] rbs, 21.1.1, Windows: <https://github.com/salihcantekin/rbs/blob/HEAD/docs/adr/0089-recording-markers-and-editor-project-export.md>
- [R7a] Resolve MCP round trips: <https://github.com/samuelgursky/davinci-resolve-mcp/blob/main/docs/reference/roundtrip-rich-fidelity.md>
- [R7b] Studio 21.1.0.17: <https://github.com/samuelgursky/davinci-resolve-mcp/issues/324>
- [R8] aprender, Studio 20.3.2: <https://github.com/paiml/aprender/blob/HEAD/docs/specifications/SIMBAKE-001-S0R-resolve-spike.md>
- [R9] takesift, 21.2.0.6 free, Windows: <https://github.com/Udaycreate/takesift/pull/3>, and [R9b] <https://github.com/Udaycreate/cuefold>
- [R10] MakeMyClip, 21.2.1 free, Mac: <https://github.com/MakeMyClip/editor/pull/177>
- [R11] cutroom, 21.1.2: <https://github.com/AksharP5/cutroom/pull/303>, and [R11b] <https://github.com/AksharP5/cutroom/pull/447>
- [R14] FlightSync, free edition: <https://github.com/renanbsantos/FlightSync/pull/2>
- [R15] palmier-pro: <https://github.com/palmier-io/palmier-pro/pull/361>
- [R16] ai-director, Studio 21: <https://github.com/striwmt/ai-director/issues/1>
- [F1] FFmpeg ticket 9492: <https://trac.ffmpeg.org/ticket/9492>

Guides

- [V4] <https://prelap.io/blog/export-video-feedback-markers-to-your-nle>
- [V5] <https://rec.review/en/blog/davinci-resolve-import-markers>
- [V6] <https://wifitoss.com/davinci-resolve-markers>
- [V7] <https://earwig.io/field-notes/markers-into-davinci-resolve>
