"""Generate a common 720p30 and 48 kHz fixture from pinned media."""

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import urllib.request
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from .audio import AV_PILOT, RATE, VOICE_PILOT, pilot, read_wav, write_wav
from .y4m import FPS, Stream, Video, barcode

# The clip each A/V epoch plays, under the name its policy gives. Add a clip, never change one: published runs played it.
CLIPS = {
    "sintel": (
        "https://corpus.moq.dev/sintel-face.mkv",
        "ed5bda4a27081a86dccf498e4f2cdddb44c2a86e012d67ddcb05cb6c2c3c24f8",
    ),
    "tears-of-steel": (
        "https://corpus.moq.dev/tears-of-steel-bridge.mkv",
        "baddabafa00f497008fb0d03cf5077f548afc26d8d2ef9116fa983c3a38c2eb1",
    ),
}
SPEECH = (
    "https://raw.githubusercontent.com/google/visqol/v3.3.3/testdata/clean_speech/CA01_01.wav",
    "9d150f092cd14a98c2ae2ff8ca8e5bc9445e245a95db5074ca75103bad61ae16",
)


USER_AGENT = "moq-bench/1"


def default_cache() -> Path:
    """Return the cache directory used by every benchmark entry point."""
    configured = os.environ.get("BENCH_CACHE_DIR")
    if configured:
        return Path(configured).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".cache") / "moq-bench"

VOICE_MANIFEST = (
    "https://corpus.moq.dev/voice-epoch-1/v2/manifest.json",
    "9506745a91f46667dcfce0f2799afc49df6c3ade0b86b0d63734f96d522568a6",
)
VOICE_ASSETS = (
    ("caller-turn-01", "https://corpus.moq.dev/voice-epoch-1/caller-turn-01.wav", "81a412e45fc5584711a807c041d85bf3beb42e933899c7271454eeb227627eba"),
    ("caller-turn-02", "https://corpus.moq.dev/voice-epoch-1/v2/caller-turn-02.wav", "e423514199edfcaf4c8e0f0eaa8cb015b5eec0ac670f8f0935262e5830cc0f72"),
    ("caller-turn-03", "https://corpus.moq.dev/voice-epoch-1/caller-turn-03.wav", "1b39a962c432fad856ae62bb58b49dd00f87fd52e2699266b2f64726d7d15cbf"),
    ("caller-turn-04", "https://corpus.moq.dev/voice-epoch-1/caller-turn-04.wav", "8ac60a02b5d15f0e859c381559682575d89392906c1f81c1d1969aba4b2a5a1c"),
    ("downlink-reply-01", "https://corpus.moq.dev/voice-epoch-1/downlink-reply-01.wav", "4b6fd85831434c082d10a8dacdefb4fb27daab2734830b8c045fc5aee0f5f11e"),
    ("downlink-reply-02", "https://corpus.moq.dev/voice-epoch-1/downlink-reply-02.wav", "5aa6b84d54fca463390bbb492d65e8213358d48fb888c3c4ac06f62680fff59d"),
    ("barge-in-01", "https://corpus.moq.dev/voice-epoch-1/barge-in-01.wav", "e68d02bcdecaf87c559586dccf38421fdc6b576597b9971a4843e620ef84fdce"),
    ("barge-in-02", "https://corpus.moq.dev/voice-epoch-1/barge-in-02.wav", "dc699e27ec4d81e6cd70a3caabeb5fc6fbb121e4724bf0d985c980288da7c812"),
    ("rir-small-room", "https://corpus.moq.dev/voice-epoch-1/rir-small-room.wav", "1b36f04b9ea7ffb1f7c59fb12d7659eeea72ffd8daf9aff1a3bddc35e4d7fc5b"),
    ("rir-medium-room", "https://corpus.moq.dev/voice-epoch-1/rir-medium-room.wav", "4baf5c76b2f35439fb23475f463a85166287bd001ba286ecb8c08b3c9122fde1"),
    ("rir-large-room", "https://corpus.moq.dev/voice-epoch-1/rir-large-room.wav", "ff4d9eeabeba0c260a8f51d6c3f729d804eee9cae8abb6ed338a7072fc2abcaf"),
)
VOICE_ROLES = {
    **{f"caller-turn-{i:02d}": ("caller_prompt", f"caller-turn-{i:02d}.wav") for i in range(1, 5)},
    **{f"downlink-reply-{i:02d}": ("downlink_reply", f"downlink-reply-{i:02d}.wav") for i in range(1, 3)},
    **{f"barge-in-{i:02d}": ("barge_in", f"barge-in-{i:02d}.wav") for i in range(1, 3)},
    "rir-small-room": ("rir", "rir-small-room.wav"),
    "rir-medium-room": ("rir", "rir-medium-room.wav"),
    "rir-large-room": ("rir", "rir-large-room.wav"),
}


def validate_voice_manifest(manifest: dict) -> None:
    """Reject a manifest that cannot produce the immutable voice fixture."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("unsupported voice corpus manifest schema")
    if (manifest.get("suite"), manifest.get("version"), manifest.get("epoch"), manifest.get("sample_rate_hz"), manifest.get("channels"), manifest.get("sample_format")) != ("voice", "voice-epoch-1", 1, RATE, 1, "pcm_s16le"):
        raise ValueError("invalid voice corpus format or epoch")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or len(assets) != len(VOICE_ASSETS):
        raise ValueError("voice corpus must contain exactly 11 assets")
    expected = {item[0]: item[1:] for item in VOICE_ASSETS}
    seen = set()
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("id") not in expected:
            raise ValueError("unexpected voice corpus asset")
        if asset["id"] in seen or (asset.get("role"), asset.get("path")) != VOICE_ROLES[asset["id"]]:
            raise ValueError(f"invalid or duplicate voice corpus asset {asset.get('id')}")
        seen.add(asset["id"])
        url, digest = expected[asset["id"]]
        if (asset.get("url"), asset.get("sha256")) != (url, digest):
            raise ValueError(f"unpinned voice corpus asset {asset.get('id')}")
        for key, expected_value in (("sample_rate_hz", RATE), ("channels", 1), ("sample_format", "pcm_s16le")):
            if key in asset and asset[key] != expected_value:
                raise ValueError(f"invalid {key} for {asset['id']}")
    if seen != set(expected):
        raise ValueError("voice corpus asset set is incomplete")


def stamp_voice(manifest: dict, files: dict[str, Path], output: Path, pilot_chip_samples: int = VOICE_PILOT["pilot_chip_samples"],
                pilot_seed: int = VOICE_PILOT["pilot_seed"]) -> None:
    """Write pilot-stamped speech and untouched room responses."""
    validate_voice_manifest(manifest)
    if type(pilot_chip_samples) is not int or pilot_chip_samples <= 0 or (math.gcd(pilot_chip_samples, 128) != 1 and pilot_chip_samples != 8):
        raise ValueError("invalid pilot chip length")
    if type(pilot_seed) is not int or pilot_seed < 0:
        raise ValueError("invalid pilot seed")
    if output.exists():
        raise FileExistsError(f"voice fixture already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=f".{output.name}.") as temp:
        staged = Path(temp)
        written = []
        for asset in manifest["assets"]:
            source = files[asset["id"]]
            samples = read_wav(source)
            if asset["role"] in {"caller_prompt", "downlink_reply", "barge_in"}:
                config = {**VOICE_PILOT, "pilot_seed": pilot_seed, "pilot_chip_samples": pilot_chip_samples,
                          "pilot_chip_rate_hz": RATE / pilot_chip_samples}
                samples = np.clip(samples.astype(np.int32) + pilot(len(samples), config), -32768, 32767).astype("<i2")
            name = asset["path"]
            write_wav(staged / name, samples)
            written.append(dict(asset, pilot_chip_samples=pilot_chip_samples,
                                pilot_amplitude=VOICE_PILOT["pilot_amplitude"], pilot_seed=pilot_seed))
        corpus = dict(manifest)
        corpus["manifest_sha256"] = VOICE_MANIFEST[1]
        corpus.update(VOICE_PILOT, pilot_seed=pilot_seed, pilot_chip_samples=pilot_chip_samples,
                      pilot_chip_rate_hz=RATE / pilot_chip_samples)
        corpus["assets"] = written
        (staged / "corpus.json").write_text(json.dumps(corpus, indent=2, sort_keys=True) + "\n")
        result = staged / "result"
        result.mkdir()
        for item in tuple(staged.iterdir()):
            if item != result:
                item.rename(result / item.name)
        result.rename(output)


def stamp_voice_from_cache(cache: Path, output: Path) -> None:
    """Fetch, verify, and stamp the pinned live voice corpus."""
    manifest_path = fetch(cache, VOICE_MANIFEST)
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid voice corpus manifest JSON") from error
    validate_voice_manifest(manifest)
    files = {asset_id: fetch(cache, (url, digest)) for asset_id, url, digest in VOICE_ASSETS}
    from .voice import registry
    policy = registry.policy()
    stamp_voice(manifest, files, output, int(policy.get("pilot_chip_samples", VOICE_PILOT["pilot_chip_samples"])),
                int(policy.get("pilot_seed", VOICE_PILOT["pilot_seed"])))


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


def stamp(video: Video | Stream, speech: np.ndarray, output: Path, durations=(), *, duration=None, decoder=None):
    """Publish all requested lengths together, only after the decoder succeeds."""
    if duration is not None and durations:
        raise ValueError("choose either a single duration or multiple durations")
    for seconds in durations if duration is None else (duration,):
        if type(seconds) is not int or not 0 < seconds * FPS <= 2**16:
            raise ValueError("duration must fit positive playback and 16-bit frame IDs")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise FileExistsError(f"fixture already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=f".{output.name}.") as temp:
        staged = Path(temp) / "result"
        _stamp(video, speech, staged, durations, duration)
        if decoder is not None and decoder.wait():
            raise subprocess.CalledProcessError(decoder.returncode, decoder.args)
        staged.rename(output)


def _stamp(video, speech, output, durations, duration):
    """Assign IDs after frame-rate conversion and mix a unique pilot into speech."""
    if (video.width, video.height, video.rate) != (1280, 720, "30:1"):
        raise ValueError("expected a nonempty 720p30 fixture")
    if not len(speech):
        raise ValueError("missing speech")
    # Each shorter fixture is a prefix of the longest, including the pilot.
    targets = {seconds * FPS: output / str(seconds) for seconds in durations} or {duration * FPS if duration else None: output}
    frames = 0
    with ExitStack() as stack:
        writers = {}
        for limit, directory in targets.items():
            directory.mkdir(parents=True, exist_ok=True)
            out = stack.enter_context((directory / "video.y4m").open("wb"))
            out.write(b"YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n")
            writers[limit] = out
        for index, frame in enumerate(video):
            strip = barcode(index, video.width)
            for limit, out in writers.items():
                if limit is None or index < limit:
                    out.write(b"FRAME\n")
                    out.write(strip)
                    out.write(memoryview(frame)[len(strip):])
            frames += 1
    if not frames or (None not in targets and frames != max(targets)):
        raise ValueError("incomplete 720p30 fixture")
    count = frames * RATE // FPS
    samples = np.resize(speech, count) * 0.98 + pilot(count, AV_PILOT)
    for limit, directory in targets.items():
        expected = limit or frames
        length = expected * RATE // FPS
        write_wav(directory / "audio.wav", samples[:length])
        if len(Video(directory / "video.y4m")) != expected or len(read_wav(directory / "audio.wav")) != length:
            raise ValueError(f"incomplete fixture at {directory}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, default=default_cache())
    parser.add_argument("--clip", choices=CLIPS, default="sintel", help="the picture to stamp (default: %(default)s)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--voice", action="store_true", help="stamp the voice-epoch-1 corpus")
    mode.add_argument("--duration", type=int, help="loop the unstamped clip to this many seconds")
    mode.add_argument("--durations", type=int, nargs="+", help="stamp each duration in its own numbered subdirectory")
    args = parser.parse_args()
    if args.voice:
        stamp_voice_from_cache(args.cache, args.output)
        return
    loop = []
    length = []
    durations = args.durations or ([] if args.duration is None else [args.duration])
    if durations:
        if not all(0 < seconds * FPS <= 2**16 for seconds in durations):
            parser.error("duration must fit positive playback and 16-bit frame IDs")
        loop = ["-stream_loop", "-1"]
        length = ["-frames:v", str(max(durations) * FPS)]
    command = [
        "ffmpeg",
        "-v",
        "error",
        *loop,
        "-i",
        fetch(args.cache, CLIPS[args.clip]),
        *length,
        "-vf",
        "fps=30",
        "-pix_fmt",
        "yuv420p",
        "-f",
        "yuv4mpegpipe",
        "-",
    ]
    speech = read_wav(fetch(args.cache, SPEECH))
    # Raw 720p is 41 MB/s, so stamp it as it is decoded instead of storing it twice.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as decoder:
        stamp(Stream(decoder.stdout), speech, args.output, args.durations or (), duration=args.duration, decoder=decoder)


if __name__ == "__main__":
    main()
