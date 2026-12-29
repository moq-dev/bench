"""Download and verify every pinned asset needed by a benchmark suite."""

import argparse
import fcntl
from pathlib import Path

from grader import perceptual
from grader.stamp import SPEECH, VIDEO, VOICE_ASSETS, VOICE_MANIFEST, default_cache, fetch
from grader.voice.model import model_dir


def prefetch(suite: str = "all", cache: Path | None = None) -> None:
    cache = cache or default_cache()
    if suite in ("av", "all"):
        for name, asset in (("video", VIDEO), ("speech", SPEECH)):
            print(f"fetching {name}")
            fetch(cache, asset)
    if suite in ("voice", "all"):
        print("fetching voice manifest")
        fetch(cache, VOICE_MANIFEST)
        for asset_id, url, digest in VOICE_ASSETS:
            print(f"fetching voice/{asset_id}")
            fetch(cache, (url, digest))
        print("fetching voice Parakeet model")
        model_dir(cache)
    print("fetching perceptual model weights")
    perceptual.prefetch(cache, aec=suite != "av")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("av", "voice", "all"), default="all")
    parser.add_argument("--cache", type=lambda value: Path(value).expanduser(), default=default_cache())
    args = parser.parse_args(argv)
    args.cache.mkdir(parents=True, exist_ok=True)
    with (args.cache / ".prefetch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prefetch(args.suite, args.cache)


if __name__ == "__main__":
    raise SystemExit(main())
