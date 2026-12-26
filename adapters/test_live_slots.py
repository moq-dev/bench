"""Real cross-process locks with a private slot directory."""

import fcntl
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from adapters import live_slots


class Slots(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "slots"
        self.enterContext(patch.object(live_slots, "ROOT", self.root))

    def test_shared_across_shells(self):
        # The child holds one slot until its stdin closes.
        script = """
import sys
from pathlib import Path
from adapters import live_slots
live_slots.ROOT = Path(sys.argv[1])
with live_slots.live_slot():
    print("ready", flush=True)
    sys.stdin.read()
"""
        with subprocess.Popen([sys.executable, "-c", script, self.root], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, umask=0o077, env={**os.environ, "TMPDIR": str(self.root.parent)}) as child:
            self.assertEqual(child.stdout.readline(), b"ready\n")
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)
            with ExitStack() as stack:
                for _ in range(3):
                    stack.enter_context(live_slots.live_slot())
                slots = list(self.root.iterdir())
                self.assertEqual(len(slots), 4)
                for path in slots:
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
                    with path.open() as probe, self.assertRaises(BlockingIOError):
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(child.returncode, 0)
        for path in slots:
            with path.open() as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_refuses_symlinks(self):
        self.root.symlink_to(self.root.parent)
        with self.assertRaises(OSError), live_slots.live_slot():
            self.fail("followed directory symlink")
        self.root.unlink()
        self.root.mkdir()
        for slot in range(4):
            (self.root / str(slot)).symlink_to(__file__)
        with self.assertRaises(OSError), live_slots.live_slot():
            self.fail("followed slot symlink")
