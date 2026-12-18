"""Generate a common 720p30 and 48 kHz fixture from pinned media."""

import argparse
import hashlib
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

from .audio import RATE, read_wav, write_wav
from .y4m import FPS, Video, barcode

VIDEO = (
    "https://corpus.moq.dev/sintel-face.mkv",
    "ed5bda4a27081a86dccf498e4f2cdddb44c2a86e012d67ddcb05cb6c2c3c24f8",
)
SPEECH = (
    "https://raw.githubusercontent.com/google/visqol/v3.3.3/testdata/clean_speech/CA01_01.wav",
    "9d150f092cd14a98c2ae2ff8ca8e5bc9445e245a95db5074ca75103bad61ae16",
)


USER_AGENT = "moq-bench/1"


def fetch(cache: Path, asset: tuple[str, str]) -> Path:
    """Verify both downloads and cache hits before use."""
    url, digest = asset
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / digest
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        source = path if path.exists() else Path(temp) / "download"
        if source != path:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=60) as response, source.open("wb") as out:
                shutil.copyfileobj(response, out)
        with source.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError(f"SHA-256 mismatch for {url} at {source}")
        if source != path:
            source.replace(path)
    return path


def stamp(video: Video, speech: np.ndarray, output: Path):
    """Assign IDs after frame-rate conversion and mix a unique pilot into speech."""
    if (video.width, video.height, video.rate) != (1280, 720, "30:1") or not len(video):
        raise ValueError("expected a nonempty 720p30 fixture")
    if not len(speech):
        raise ValueError("missing speech")
    output.mkdir(parents=True, exist_ok=True)
    with (output / "video.y4m").open("wb") as out:
        out.write(b"YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n")
        for index, frame in enumerate(video):
            strip = barcode(index, video.width)
            out.write(b"FRAME\n")
            out.write(strip)
            out.write(frame[len(strip) :])
    count = len(video) * RATE // FPS
    # A non-repeating 6 kchip/s pilot disambiguates loops and quiet passages.
    pilot = np.random.default_rng(1).choice([-400, 400], count // 8).repeat(8)
    write_wav(output / "audio.wav", np.resize(speech, count) * 0.98 + pilot)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/moq-bench")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        raw = Path(temp) / "source.y4m"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                fetch(args.cache, VIDEO),
                "-vf",
                "fps=30",
                "-pix_fmt",
                "yuv420p",
                raw,
            ],
            check=True,
        )
        stamp(Video(raw), read_wav(fetch(args.cache, SPEECH)), args.output)


if __name__ == "__main__":
    main()
