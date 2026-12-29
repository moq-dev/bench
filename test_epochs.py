"""Keep published profiles immutable and the active graders on their declared epochs."""

import hashlib
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from grader import report as av
from grader.voice import registry, report as voice
from runner import matrix

ROOT = Path(__file__).resolve().parent
LOCK = json.loads((ROOT / "profiles/LOCK.json").read_text())


def verify_digest(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"published profile changed: {path}")


class Epochs(unittest.TestCase):
    def test_published_profiles(self):
        for name, digest in LOCK.items():
            with self.subTest(path=name):
                verify_digest(ROOT / name, digest)
        # Staged epochs can still change. A/V joins the lock at first publication.
        published = [epoch for number, epoch in registry.EPOCHS.items() if number <= registry.ACTIVE and epoch.published]
        self.assertEqual({epoch.policy for epoch in published}, LOCK.keys())
        for epoch in published:
            registry.policy(epoch)  # Checks both the epoch and its schema against epochs.toml.
            for path in (ROOT / epoch.policy).parent.rglob("*"):
                if path.is_file():
                    self.assertIn(str(path.relative_to(ROOT)), LOCK)

    def test_changed_historical_profile_fails(self):
        name = registry.EPOCHS[1].policy
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "policy.toml"
            copy.write_bytes((ROOT / name).read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "published profile changed"):
                verify_digest(copy, LOCK[name])

    def test_active_profiles(self):
        active = registry.EPOCHS[registry.ACTIVE]
        self.assertEqual((voice.EPOCH, voice.SCHEMA_VERSION), (active.number, active.schema_version))
        folder = ROOT / f"profiles/epoch-{av.EPOCH}"
        self.assertEqual(matrix.POLICY, tomllib.loads((folder / "policy.toml").read_text()))
        self.assertEqual(matrix.SCENARIOS, tomllib.loads((folder / "scenarios.toml").read_text())["scenarios"])
