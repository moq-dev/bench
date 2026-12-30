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


def _permissions(path, writable, files_writable=False, *, root=True):
    """Set permissions on a cache entry without following its eventual link."""
    for child in path.rglob("*"):
        if child.is_symlink():
            continue
        if child.is_dir():
            os.chmod(child, child.stat().st_mode | 0o700 if writable else child.stat().st_mode & ~0o222)
        elif not writable and not files_writable:
            os.chmod(child, child.stat().st_mode & ~0o222)
    if root:
        os.chmod(path, path.stat().st_mode | 0o700 if writable else path.stat().st_mode & ~0o222)


def cached(directory, identify, link, build):
    name = identify()
    cache = default_cache().resolve() / directory
    cache.mkdir(parents=True, exist_ok=True)
    entry = cache / name
    artifact = entry / link.name
    with (cache / f".{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Drop malformed or half-published entries before publishing a replacement.
        valid = False
        if os.path.lexists(entry):
            try:
                valid = (entry.is_dir() and not entry.is_symlink() and artifact.exists()
                         and not (entry.stat().st_mode & 0o222))
            except OSError:
                pass
        if os.path.lexists(entry) and not valid:
            if entry.is_dir() and not entry.is_symlink():
                _permissions(entry, writable=True)
                shutil.rmtree(entry)
            else:
                entry.unlink()
        if not os.path.lexists(entry):
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                staged = Path(temp) / name
                staged.mkdir()
                build(staged / link.name)
                (staged / link.name).stat()
                # A checkout can change while we wait for the lock or the compiler.
                if identify() != name:
                    raise RuntimeError(f"inputs changed while building {name}")
                _permissions(staged, writable=False, files_writable=directory == "site-modules", root=False)
                staged.rename(entry)
                os.chmod(entry, entry.stat().st_mode & ~0o222)
        elif identify() != name:
            raise RuntimeError(f"inputs changed while waiting for {name}")
        artifact.stat()
    link.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=link.parent) as temp:
        new = Path(temp) / link.name
        new.symlink_to(artifact)
        new.replace(link)
