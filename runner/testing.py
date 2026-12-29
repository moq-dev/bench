"""Helpers that both suites' runner tests share."""

import json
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


def host_log(*, idle=50, wait=0):
    """Two complete intervals, with the longest wait in the final sample."""
    return "".join(json.dumps(dict(time_ns=i * 10**9, cpu_s=(100 - idle) * i, idle_s=idle * i, steal_s=0,
                                   used_bytes=1024, max_wait=dict(wait_ms=wait if i == 2 else 0))) + "\n"
                   for i in range(3))
