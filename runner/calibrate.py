"""Reproduce the selected epoch's Clean calibration independently of contender adapters."""

import subprocess
import tempfile
from pathlib import Path

import numpy as np

from grader import audio, video
from grader.y4m import Video
from .common import CLIP, ROOT


def main():
    """Measure the pinned ten-second fixture with neutral codec settings."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        subprocess.run([ROOT / "grader/stamp", root, "--clip", CLIP], check=True)
        source = Video(root / "video.y4m")
        speech = audio.read_wav(root / "audio.wav")
        for codec, rates in (("libopus", (32, 48, 64)), ("libx264", (1500, 2500, 4000))):
            for rate in rates:
                work = root / str(rate)
                work.mkdir()
                if codec == "libopus":
                    name, encoded = "audio.wav", "stream.opus"
                    options = ["-c:a", codec, "-b:a", f"{rate}k"]
                else:
                    name, encoded = "video.y4m", "stream.mp4"
                    options = ["-c:v", codec, "-preset", "veryfast", "-tune", "zerolatency", "-b:v", f"{rate}k"]
                subprocess.run(["ffmpeg", "-v", "error", "-i", root / name, *options, encoded], cwd=work, check=True)
                subprocess.run(["ffmpeg", "-v", "error", "-i", encoded, name], cwd=work, check=True)
                if codec == "libopus":
                    pcm = audio.read_wav(work / name)
                    score, _ = audio.measure(speech, pcm, np.arange(len(pcm)) / 48, work)
                else:
                    capture = Video(work / name)
                    frames = [video.Presentation(i * 1000 / 30, capture.width, capture.height)
                              for i in range(len(capture))]
                    rows = video.timeline(source, capture, frames, [None] * (len(speech) // audio.STEP), 0)
                    score, _ = video.measure(source, capture, rows, work, 0)
                print(codec, rate, score)


if __name__ == "__main__":
    main()
