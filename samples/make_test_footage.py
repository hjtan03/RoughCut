#!/usr/bin/env python3
"""Synthesize test footage with known contents (no external media).

Speech is synthesized with macOS `say` or `espeak-ng`; pictures are ffmpeg test
patterns. Writes a `<file>.words.json` transcript next to each clip with the true
word timings, so the pipeline can be tested without a Whisper model
(set `transcriber = "sidecar"` in roughcut.toml).

    python samples/make_test_footage.py OUT_DIR

Clips:
  A_talk.mov      29.97 fps, timecode 01:00:00;00, two shots (camera cut at 9.0 s),
                  pauses, an "um", a false start + retake, a loud laugh-like burst
  B_broll.mp4     30 fps, no speech, street-noise audio, 4 shots incl. a dark one and a camera flash
  C_portrait.mp4  1080x1920 phone clip, 30 fps, one line; recorded first (capture-time ordering)
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

SR = 48000


def tts(text: str, out: Path) -> float:
    if shutil.which("say"):
        aiff = out.with_suffix(".aiff")
        subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), text], check=True)
        src = aiff
    elif shutil.which("espeak-ng"):
        src = out.with_suffix(".raw.wav")
        subprocess.run(["espeak-ng", "-v", "en-us", "-s", "165", "-w", str(src), text], check=True)
    else:
        sys.exit("needs macOS `say` or `espeak-ng`")
    # Trim synthesizer padding so word timings are tight.
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-af",
            "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
            "silenceremove=start_periods=1:start_threshold=-45dB,areverse",
            "-ar",
            str(SR),
            "-ac",
            "1",
            str(out),
        ],
        check=True,
    )
    with wave.open(str(out)) as w:
        return w.getnframes() / w.getframerate()


def silence(dur: float, out: Path, noise: float = 0.0) -> None:
    if noise:
        src = f"anoisesrc=c=pink:r={SR}:a={noise}"
    else:
        src = f"anullsrc=r={SR}:cl=mono"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", src, "-t", f"{dur}", "-ac", "1", str(out)], check=True
    )


def concat_audio(parts: list[Path], out: Path) -> None:
    lst = out.with_suffix(".txt")
    lst.write_text("\n".join(f"file '{p}'" for p in parts))
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lst),
            "-ar",
            str(SR),
            "-ac",
            "1",
            str(out),
        ],
        check=True,
    )


def words_for(text: str, start: float, dur: float) -> list[list]:
    """Spread words over the phrase proportionally to their length."""
    toks = text.split()
    weights = [len(t) + 2 for t in toks]
    total = sum(weights)
    t = start
    out = []
    for tok, w in zip(toks, weights):
        d = dur * w / total
        out.append([round(t, 3), round(t + d * 0.92, 3), tok, 0.95])
        t += d
    return out


def talk_track(script: list, tmp: Path, name: str, floor_noise: float = 0.002) -> tuple[Path, float, list, list]:
    """script: list of ("say", text) | ("gap", seconds) | ("laugh", seconds). Returns wav, duration, words, segments."""
    parts, words, segments = [], [], []
    t = 0.0
    for k, (kind, val) in enumerate(script):
        p = tmp / f"{name}_{k}.wav"
        if kind == "say":
            d = tts(val, p)
            # mix a little room noise so silences aren't digital zero
            ws = words_for(val, t, d)
            if kind == "say" and val.strip().lower() in ("um", "uh"):
                ws = [[round(t, 3), round(t + d, 3), val, 0.9]]
            segments.append(list(range(len(words), len(words) + len(ws))))
            words += ws
        elif kind == "gap":
            silence(val, p, noise=floor_noise)
            d = val
        elif kind == "laugh":
            silence(val, p, noise=0.25)
            d = val
        parts.append(p)
        t += d
    wav = tmp / f"{name}.wav"
    concat_audio(parts, wav)
    return wav, t, words, segments


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---------------- A: talking, 29.97 fps, timecode, camera cut at 9.0 s
        script = [
            ("gap", 1.2),
            ("say", "Hey everyone, welcome back to the channel."),
            ("gap", 1.4),  # long pause -> removed
            ("say", "Today we are in Taipei."),
            ("gap", 0.25),
            ("say", "um"),  # filler -> removed
            ("gap", 0.25),
            ("say", "and the night market is huge."),
            ("gap", 1.0),
            ("laugh", 1.0),  # loud non-speech -> kept
            ("gap", 0.8),
            ("say", "So the first thing we are going to"),  # false start
            ("gap", 0.9),
            ("say", "So the first thing we are going to try is the stinky tofu."),
            ("gap", 1.6),
            ("say", "Let me know what you think in the comments."),
            ("gap", 1.5),
        ]
        wav, dur, words, segs = talk_track(script, tmp, "A")
        a = out_dir / "A_talk.mov"
        # two shots: testsrc2 until 9.0 s, then smptehdbars (camera cut inside the file)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=s=1920x1080:r=30000/1001:d=9.0",
                "-f",
                "lavfi",
                "-i",
                f"smptehdbars=s=1920x1080:r=30000/1001:d={dur - 9.0:.3f}",
                "-i",
                str(wav),
                "-filter_complex",
                "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                "-map",
                "[v]",
                "-map",
                "2:a",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ar",
                str(SR),
                "-ac",
                "2",
                "-timecode",
                "01:00:00;00",
                "-metadata",
                "creation_time=2026-07-03T10:00:00Z",
                "-shortest",
                str(a),
            ],
            check=True,
        )
        (a.parent / (a.name + ".words.json")).write_text(
            json.dumps({"language": "en", "words": words, "segments": segs})
        )

        # ---------------- B: b-roll, no speech, street noise, 4 shots incl. dark + flash
        b = out_dir / "B_broll.mp4"
        shots = [
            ("testsrc2=s=1920x1080:r=30", 4.0),
            ("mandelbrot=s=1920x1080:r=30", 5.0),
            ("color=c=0x080808:s=1920x1080:r=30", 2.5),  # very dark shot
            ("rgbtestsrc=s=1920x1080:r=30", 4.0),
        ]
        inputs = []
        for src, d in shots:
            inputs += ["-f", "lavfi", "-t", f"{d}", "-i", src]
        n = len(shots)
        # camera flash: 2 white frames inside shot 2 at 6.0 s
        fc = "".join(f"[{i}:v]format=yuv420p,setsar=1[s{i}];" for i in range(n))
        fc += "".join(f"[s{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[c];"
        fc += "[c]drawbox=x=0:y=0:w=iw:h=ih:color=white@1:t=fill:enable='between(t,6.0,6.06)'[v]"
        total = sum(d for _, d in shots)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                *inputs,
                "-f",
                "lavfi",
                "-i",
                f"anoisesrc=c=brown:r={SR}:a=0.08:d={total}",
                "-filter_complex",
                fc,
                "-map",
                "[v]",
                "-map",
                f"{n}:a",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-metadata",
                "creation_time=2026-07-03T10:05:00Z",
                str(b),
            ],
            check=True,
        )

        # ---------------- C: portrait phone clip, recorded first
        wav_c, dur_c, words_c, segs_c = talk_track(
            [("gap", 0.6), ("say", "Okay we just landed, let's go."), ("gap", 0.8)], tmp, "C"
        )
        c = out_dir / "C_portrait.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=s=1080x1920:r=30:d={dur_c:.3f}",
                "-i",
                str(wav_c),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "30",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-shortest",
                "-metadata",
                "creation_time=2026-07-03T09:00:00Z",
                str(c),
            ],
            check=True,
        )
        (c.parent / (c.name + ".words.json")).write_text(
            json.dumps({"language": "en", "words": words_c, "segments": segs_c})
        )
    print(f"wrote test footage to {out_dir}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "samples/raw"))
