"""Limit real-time test captures across processes and checkouts on one Linux host."""

import errno
import fcntl
import itertools
import os
import pwd
import random
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

ROOT = Path("/tmp")
# Each pool gets a quarter of the cores. Values are the default cap and
# host GiB per slot, reserving more RAM for Chromium than native calls.
_LIMITS = {"browser": (16, 6), "native": (32, 2)}
_turn = itertools.count(os.getpid())


def pool_size(pool="browser"):
    """Return the number of slots this process may use in the named pool."""
    if pool not in _LIMITS:
        raise ValueError(f"unknown live slot pool: {pool!r}")
    name = f"BENCH_LIVE_SLOTS_{pool.upper()}"
    value = os.environ.get(name)
    if value is not None:
        if not value.isascii() or not value.isdecimal() or int(value) == 0:
            raise ValueError(f"{name} must be a positive integer")
        return int(value)
    maximum, gib_per_slot = _LIMITS[pool]
    cores = len(os.sched_getaffinity(0))
    ram_gib = psutil.virtual_memory().total // (1 << 30)
    return max(1, min(maximum, cores // 4, ram_gib // gib_per_slot))


def _open(directory, slot):
    fd = os.open(str(slot), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("expected a regular live test slot")
    return os.fdopen(fd, "rb")


def _populate(directory, count):
    for slot in range(count):
        try:
            _open(directory, slot).close()
        except FileNotFoundError:
            # Add a missing inode without replacing one that another process may lock.
            with tempfile.NamedTemporaryFile(dir=ROOT) as new:
                os.fchmod(new.fileno(), 0o644)
                try:
                    os.link(new.name, str(slot), dst_dir_fd=directory)
                except FileExistsError:
                    _open(directory, slot).close()


@contextmanager
def _directory(pool, count):
    root = ROOT / f"moq-bench-live-slots-{pool}"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory = os.open(root, flags)
    except FileNotFoundError:
        # Publish all default slots together, even with umask 077. Other users
        # cannot grow the 0755 directory if its creator chose a smaller override.
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            directory = os.open(tmp, flags)
            try:
                _populate(directory, max(count, _LIMITS[pool][0]))
                os.fchmod(directory, 0o755)
                try:
                    os.rename(tmp, root)
                except OSError as error:
                    if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                        raise
            finally:
                os.close(directory)
        directory = os.open(root, flags)
    try:
        try:
            _populate(directory, count)
        except PermissionError as error:
            name = f"BENCH_LIVE_SLOTS_{pool.upper()}"
            uid = os.fstat(directory).st_uid
            try:
                owner = pwd.getpwuid(uid).pw_name
            except KeyError:
                owner = str(uid)
            raise PermissionError(
                f"cannot grow {root} for {name}={count}: directory is owned by {owner}"
            ) from error
        yield directory
    finally:
        os.close(directory)


@contextmanager
def live_slot(pool="browser"):
    """Take any free slot, revisiting the entire pool after each busy sweep."""
    count = pool_size(pool)
    with _directory(pool, count) as directory:
        first = next(_turn) % count
        while True:
            for offset in range(count):
                with _open(directory, (first + offset) % count) as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    yield
                    return
            first = (first + 1) % count
            time.sleep(random.uniform(0.020, 0.030))
