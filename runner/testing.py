"""Helpers that both suites' runner tests share."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from .netns import UNSHARE

on_linux = unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")


class Folder(unittest.TestCase):
    """A test with an empty folder of its own at `root`."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)


def in_netns(*args, **options):
    """Run Python in a fresh namespace, and return what it printed."""
    return subprocess.check_output([*UNSHARE, sys.executable, *args], text=True, **options)


def receipts(root, cells, seeds, names, report, fingerprint):
    """Write placeholder evidence with a real report for every seed, and return its hashes."""
    completed = {}
    for cell in cells:
        for seed in seeds:
            path = root / cell.path / str(seed)
            path.mkdir(parents=True)
            for name in names:
                (path / name).write_text(report if name == "report.json" else "test fixture")
            completed[cell, seed] = fingerprint(path)
    return completed
