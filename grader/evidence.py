"""Render the capture on its actual presentation clock, including gaps."""

import math
import os
import subprocess
from pathlib import Path

import numpy as np

from .audio import write_wav
from .video import freeze, playout_end, playout_start
from .y4m import FPS, FRAME_MS, Video


def timecode(index):
    """Convert a 30 fps tick into a SubRip timestamp."""
    seconds, milliseconds = divmod(round(index * FRAME_MS), 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{seconds:02},{milliseconds:03}"


def render(reference: Path, cap, rows, pcm, clock, audio_end, path: Path, warmup_s=0, threads=None):
    """Replay the sender and receiver side by side with live timing measurements."""
    temp = path.parent.parent
    source = Video(reference / "video.y4m")
    video_end = playout_end(len(source), rows)
    scored = playout_start(rows, warmup_s) if warmup_s else 0
    end = max(len(source), math.ceil(max(audio_end, video_end) / FRAME_MS - 1e-9))
    audio = np.zeros(end * 48000 // FPS, dtype="<i2")
    indices = np.rint(clock * 48).astype(int)
    keep = indices < round(audio_end * 48)
    audio[indices[keep]] = pcm[keep]
    write_wav(temp / "playback.wav", audio)

    black = bytes([16]) * (cap.width * cap.height) + bytes([128]) * (cap.size // 3)
    index = -1
    changed = None
    shown = []
    with (temp / "hud.srt").open("w") as hud:
        for tick in range(end):
            now = tick * FRAME_MS
            while (
                now < video_end and index + 1 < len(rows) and rows[index + 1]["capture_ms"] <= now + 1e-6
            ):
                index += 1
                if rows[index]["fresh"]:
                    changed = rows[index]["capture_ms"]
            shown.append(index)
            info = "waiting for frame ID"
            if now >= video_end:
                info = "video ended"
            elif index >= 0 and rows[index]["frame_id"] is not None:
                row = rows[index]
                delay = math.floor((now - row["capture_ms"] + 1e-6) / FRAME_MS) * FRAME_MS
                sync = row["lip_sync_ms"]
                lip = "n/a" if sync is None else f"{sync - delay:+.0f} ms"
                freeze_ms = freeze(changed, now, 0) if changed is not None else 0
                info = f"latency {row['latency_ms'] + delay:.0f} ms   freeze {freeze_ms:.0f} ms   A-V {lip}"
            phase = "SCORED" if now >= scored - 1e-6 else "WARMUP"
            print(
                tick + 1,
                f"{timecode(tick)} --> {timecode(tick + 1)}",
                f"Left: reference    Right: received   {phase}   {info}",
                "",
                sep="\n",
                file=hud,
            )

    font_dir = Path(os.environ["GRADER_FONT"]).parent
    graph = (
        f"[0:v]scale=640:360,setsar=1,tpad=stop_mode=clone:stop={end - len(source)}[left];"
        "[1:v]scale=640:360,setsar=1[right];[left][right]hstack,"
        f"subtitles=hud.srt:fontsdir={font_dir}:force_style='FontName=DejaVu Sans Mono,"
        "FontSize=10,BorderStyle=3,Outline=1,Alignment=2'[out]"
    )
    limit = ["-threads", str(threads)] if threads else []
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        (reference / "video.y4m").resolve(),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "yuv420p",
        "-s",
        f"{cap.width}x{cap.height}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
        "-i",
        "playback.wav",
        *(["-filter_complex_threads", str(threads)] if threads else []),
        "-filter_complex",
        graph,
        "-map",
        "[out]",
        "-map",
        "2:a",
        "-c:v",
        "libx264",
        *limit,
        "-preset",
        "veryfast",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        path.resolve(),
    ]
    # Piped, since a 40 s cell is over 1.6 GB of raw video to write to the SSD.
    with subprocess.Popen(command, cwd=temp, stdin=subprocess.PIPE) as encoder:
        for index in shown:
            encoder.stdin.write(black if index < 0 else cap[index])
    if encoder.returncode:
        raise subprocess.CalledProcessError(encoder.returncode, command)
