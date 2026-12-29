"""Share build outputs across checkouts, publishing each entry and link atomically."""

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from grader.stamp import default_cache


def key(files, *settings):
    # Only repo-relative file names belong in a key shared across worktrees.
    inputs = [(str(path), hashlib.sha256(path.read_bytes()).hexdigest()) for path in sorted(files)]
    return hashlib.sha256(json.dumps([os.uname().sysname, os.uname().machine, settings, inputs]).encode()).hexdigest()


def cached(directory, name, link, build):
    cache = default_cache().resolve() / directory
    cache.mkdir(parents=True, exist_ok=True)
    entry = cache / name
    artifact = entry / link.name
    with (cache / f".{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # The Bun install is a directory. Never replace it while another checkout is using it.
        if entry.exists() and not artifact.exists():
            shutil.rmtree(entry)
        if not entry.exists():
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                staged = Path(temp) / name
                staged.mkdir()
                build(staged / link.name)
                (staged / link.name).stat()
                staged.rename(entry)
        artifact.stat()
    link.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=link.parent) as temp:
        new = Path(temp) / link.name
        new.symlink_to(artifact)
        new.replace(link)
