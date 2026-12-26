"""Limit real-time test captures across processes and checkouts on one Linux host."""

import errno
import fcntl
import itertools
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

# MoQ JS could sustain four concurrent calls before the other suites joined it.
COUNT = 4
ROOT = Path("/tmp/moq-bench-live-slots")
_turn = itertools.count(os.getpid())


def _open(directory, slot):
    # With fs.protected_regular, O_CREAT can fail even for readable files owned by another user.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(str(slot), flags, dir_fd=directory)
    except FileNotFoundError:
        fd = os.open(str(slot), flags | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=directory)
        os.fchmod(fd, 0o644)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("expected a regular live test slot")
    return os.fdopen(fd, "rb")


def _directory():
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(ROOT, flags)
    except FileNotFoundError:
        pass
    # Publish all four readable files together, even with umask 077. The next user
    # needs no write access to this directory and never replaces a locked inode.
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        directory = os.open(tmp, flags)
        try:
            for slot in range(COUNT):
                _open(directory, slot).close()
            os.fchmod(directory, 0o755)
            try:
                os.rename(tmp, ROOT)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
        finally:
            os.close(directory)
    return os.open(ROOT, flags)


@contextmanager
def live_slot():
    """Take any free slot, spreading waiters across the pool when all are busy."""
    directory = _directory()
    try:
        first = next(_turn) % COUNT
        for offset in range(COUNT + 1):
            with _open(directory, (first + offset) % COUNT) as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if offset < COUNT else 0))
                except BlockingIOError:
                    continue
                yield
                return
    finally:
        os.close(directory)
