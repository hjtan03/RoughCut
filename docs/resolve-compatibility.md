# What DaVinci Resolve does with our FCPXML

Researched on 28 December 2026, when DaVinci Resolve 21.2.2 was current. **Nothing here was tried in
Resolve by this project.** It comes from Blackmagic's and Apple's documentation and from other people's
published import tests, most of them on Resolve 21.1 to 21.2.1, several on the free edition. How sure each
line is:

- **official**: Blackmagic or Apple documentation
- **reliable**: several independent people or vendors saw the same
- **one report**: a single test
- **unknown**: nothing found; the experiment that would settle it is given (E1 to E12, at the end)

Blackmagic's forum could not be read directly, so its threads are not used as evidence on their own.

## The short version

| we write | Resolve | how sure | risk |
|---|---|---|---|
| FCPXML 1.9, one file | imports, free edition included | reliable [R1, R2, R3, R9] | none |
| links to media by absolute path | link without asking | reliable [R3, R9] | low: accents and emoji in paths are unknown (E7) |
| each file's own start timecode | needed, or clips come in offline | reliable [R4, R14, R15, R16] | low: see "Timecode" |
| cuts, clip and timeline rate of one family (29.97/59.94, 25/50, 30/60) | exact to the frame | one report each [R3, R11b] | none |
| cuts, **29.97-type clips on a 30-type timeline** | in points may be counted at the wrong rate | one report [R14], plus Apple's rate table | **high if it happens** (E1) |
| variable-frame-rate phone clips | unknown | unknown | medium (E3) |
| punch-in as `adjust-transform scale` | Zoom, same value | official [M21 p.482], one report [R3] | none |
| small picture on black (`frame: inset`) as `adjust-transform scale` below 1 | Zoom, same value, black around it | official for scale [M21 p.482]; not seen below 1 | low (E12) |
| widescreen bars, and the line around an inset, as transparent clips on lane 1 | a clip on V2, like a label | reliable [R1, R2, R4] | none |
| blurred sides for upright clips (`frame: blur`) | **not written as an effect**: rendered to a new clip | see "Frame treatments" | none for the picture; the clip is no longer the camera file |
| gain and mute as `adjust-volume` | kept | reliable [R1, R5, R11] | none |
| black as `gap` | black, right place | reliable [R1, R10, R11] | none |
| labels on lane 1 and up | tracks V2 and up, right frames | reliable [R1, R2, R4] | none over a clip, low over black (E5) |
| label transparency (ProRes 4444) | on by default | official [M21 p.486], one report [R3] | low: edges (E6) |
| music on lane -1 | its own audio track; the number may differ | reliable [R1, R8] | none |
| voiceover on lane -2 | its own audio track, below music; written the same way as music (audio-only clip, starts at 0, no timecode) | by the same sources as music; not yet imported by us | low: which track number it gets |
| **markers (REVIEW notes)** | **dropped** | reliable, strong | **high: no note reaches the timeline** (E9) |
| timeline start at 0 | shown as 00:00:00:00 or 01:00:00:00; sources disagree | unknown | medium (E2) |
| captions as a separate .srt | works, but dropping it puts the *first caption* where you drop it | official [M21 p.1271] | high if dropped at the start |
| clip names such as `C001 - why` | may show the file name instead | unknown | low (E8) |

## Lanes and connected clips

Several tracks are supported (official [M21 p.482]). Positive lanes become V2 and up. An audio-only clip on
a negative lane gets its own audio track; the same with a picture would land on V1 and push the edit up [R1].
Secondary storylines become compound clips, and `srcEnable` is ignored, so a "video only" clip still brings
its sound [R1, R4]. We write neither.

## Markers

Six independent tests on 21.1 to 21.2 found no marker after an import, one of them in nine variants of the
file [R1, R2, R4, R6, R9, R11]. A general guide says otherwise without a test [V5]. The manual's table of what
FCPXML brings along has no row for markers [M21 p.482].

What does work, by several reports [V4, V5, V6, V7] and one test on 21.2.0.6 [R9b]: a marker EDL, imported by
right-clicking the timeline in the Media Pool, *Timelines > Import > Timeline Markers from EDL*. Its timecodes
have to include the timeline's start, which is the open question in E2. RoughCut does not write one yet.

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

`timeline_fps = "auto"` picks the rate most of the edit was shot at, so this only touches the odd clip from another
camera. Apple's rules also speed 23.976 and 24 fps up by 4 % on a 25 fps timeline; whether Resolve does is unknown.

## Timecode

- Drop-frame only changes the label. What matters is turning the label into a frame count, which RoughCut does. A
  drop-frame clip on a drop-frame timeline is exact [R1, R3, R11]. Our timelines are non-drop, so on a 29.97 timeline the
  display runs 3.6 s an hour behind the clock.
- Field recorders write a start time into WAV files that ffprobe does not show as timecode. Resolve uses it, and a
  file declared as starting at 0 came in offline [R15]. RoughCut declares music as starting at 0.
- Sony XAVC files flagged as non-drop linked only when read as drop-frame [R15].
- 50 and 60 fps cameras count timecode at 25 or 30. Old ffmpeg versions halved it (fixed in 2021 [F1]); how Resolve shows the
  frame digits is unknown (E4).

## Two files with one name

Resolve linked the wrong file when two in different folders had the same name, in several reports on older versions.
None was found for 21.x.

## Captions

Import the .srt, then right-click it in the Media Pool and choose *Insert Selected Subtitles to Timeline Using
Timecode* (official [M21 p.1271], used on 21.2.1 free [R10]). It follows the timeline's timecode, and our .srt counts from 0, so the
timeline has to start at 00:00:00:00. Dragging puts the first caption where you drop it.

## Import dialog

New, empty project first: the timeline's frame rate is locked once a project has media (official [M21 p.522-524]). *Use sizing
information* carries the punch-ins and is on by default in 21.1 [R3].

## Experiments that would settle the unknowns

About two minutes each, in a new empty project.

| | do | look for |
|---|---|---|
| E1 | a 10-minute 29.97 clip with burnt-in frame numbers on a 30 timeline, cuts at source frames 300 and 15000 | 15015 instead of 15000 = counted at the rounded rate |
| E2 | import the selftest | the start timecode offered in the dialog, and the timecode of the first frame |
| E3 | a cut near the end of a long phone clip | the same frame as in the preview |
| E4 | a 59.94 clip whose timecode does not end in `:00` | Start TC in the Media Pool against ffprobe |
| E5 | a label that starts on black | it is on V2, at the right frame |
| E6 | a label with a soft shadow over something white | a dark or bright rim |
| E7 | footage in a folder with an accent and an emoji in its name | it links |
| E8 | any import | `C001 - why` or the file name on the clips |
| E9 | import the selftest, open the Markers index | empty is what we expect |
| E10 | the .srt, "Using Timecode", with the timeline at 0 h and at 1 h | captions on time |
| E11 | add a marker, export FCPXML, search the file for `<marker` | none is what we expect |
| E12 | a plan with one `"frame": "inset"` item | Zoom 0.80 on the clip in the Inspector, black around the picture |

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
