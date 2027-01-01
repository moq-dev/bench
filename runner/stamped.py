"""Reuse verified stamped references under the runner's exclusive host lock."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager, ExitStack
from pathlib import Path

from grader import audio, stamp, y4m
from grader.voice import registry
from .supervisor import ChangedInputs


def _key(corpus, settings=()):
    # Include the pilot, barcode, file encoders and their constants even when a
    # worktree changes them without changing the epoch or the corpus pins.
    digest = hashlib.sha256(json.dumps([corpus, settings], sort_keys=True).encode())
    digest.update(hashlib.sha256(Path(__file__).read_bytes()).digest())
    for module in (stamp, audio, y4m):
        digest.update(hashlib.sha256(Path(module.__file__).read_bytes()).digest())
    return digest.hexdigest()


def _manifest(entry, names, *, creating=False):
    """Hash only known regular files. Never follow paths supplied by the cache."""
    files = {Path(name) for name in names}
    directories = {path.parent for path in files if path.parent != Path(".")}
    if not creating:
        files.add(Path("manifest.json"))
    if (entry.is_symlink() or not entry.is_dir()
            or {path.relative_to(entry) for path in entry.rglob("*")} != files | directories
            or any(not stat.S_ISDIR((entry / path).lstat().st_mode) for path in directories)):
        raise ValueError(f"invalid stamped directory: {entry}")
    hashes = {}
    for path in sorted(files):
        file = entry / path
        mode = file.lstat().st_mode
        if not stat.S_ISREG(mode) or (not creating and stat.S_IMODE(mode) != 0o444):
            raise ValueError(f"invalid stamped file: {file}")
        if creating:
            file.chmod(0o444)
        if path != Path("manifest.json"):
            with file.open("rb") as stream:
                hashes[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"key": entry.name, "files": hashes}


def _evict(entry):
    if entry.is_symlink() or not entry.is_dir():
        entry.unlink(missing_ok=True)
    else:
        shutil.rmtree(entry)


@contextmanager
def _cached(cache, key, names, build):
    root = cache.absolute() / "stamped"
    entry = root / key
    if os.path.lexists(entry):
        try:
            actual = _manifest(entry, names)
            if actual != json.loads((entry / "manifest.json").read_text()):
                raise ValueError(f"SHA-256 mismatch for stamped fixture: {entry}")
        except (OSError, ValueError):
            _evict(entry)
            raise
    else:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            fresh = Path(tmp) / key
            build(fresh)
            manifest = _manifest(fresh, names, creating=True)
            path = fresh / "manifest.json"
            path.write_text(json.dumps(manifest, sort_keys=True) + "\n")
            path.chmod(0o444)
            subprocess.run(["sync", "-f", str(fresh)], check=True)
            fresh.rename(entry)
    try:
        yield entry
    except ChangedInputs:
        _evict(entry)
        raise


def av_inputs(cache, program, durations, clip):
    durations = sorted(set(durations))
    @contextmanager
    def inputs():
        cache.mkdir(parents=True, exist_ok=True)
        stamped = cache / "stamped"
        stamped.mkdir(parents=True, exist_ok=True)
        for stale in stamped.glob(".assembled-*"):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
            else:
                stale.unlink(missing_ok=True)
        with ExitStack() as stack, tempfile.TemporaryDirectory(dir=stamped, prefix=".assembled-") as assembled:
            root = Path(assembled)
            for seconds in durations:
                key = _key((stamp.CLIPS[clip], stamp.SPEECH), (seconds,))

                def build(path, seconds=seconds):
                    staged = path.parent / f".{path.name}.source"
                    staged.mkdir()
                    try:
                        subprocess.run([program, staged, "--durations", str(seconds), "--clip", clip, "--cache", cache], check=True)
                        source = staged / str(seconds)
                        path.mkdir()
                        source.joinpath("video.y4m").rename(path / "video.y4m")
                        source.joinpath("audio.wav").rename(path / "audio.wav")
                    finally:
                        shutil.rmtree(staged, ignore_errors=True)

                entry = stack.enter_context(_cached(cache, key, ("video.y4m", "audio.wav"), build))
                target = root / str(seconds)
                target.mkdir()
                for name in ("video.y4m", "audio.wav"):
                    os.link(entry / name, target / name)
            yield root

    return inputs()


def voice_inputs(cache):
    policy = registry.policy()
    settings = (policy.get("epoch"), policy.get("schema_version"), policy.get("uplink_asset_id"),
                policy.get("downlink_asset_id"), policy.get("rir_asset_id"),
                policy.get("pilot_chip_samples", stamp.VOICE_PILOT["pilot_chip_samples"]),
                policy.get("pilot_seed", stamp.VOICE_PILOT["pilot_seed"]), stamp.VOICE_PILOT["pilot_amplitude"])
    key = _key((stamp.VOICE_MANIFEST, stamp.VOICE_ASSETS, stamp.VOICE_ROLES), settings)
    names = ["corpus.json", *(name for _, name in stamp.VOICE_ROLES.values())]
    return _cached(cache, key, names, lambda path: stamp.stamp_voice_from_cache(cache, path))
