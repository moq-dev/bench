"""Offline checks for the immutable Voice AI corpus fixture."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from .audio import read_wav, write_wav
from .stamp import VOICE_ASSETS, fetch, stamp_voice, validate_voice_manifest


class VoiceCorpus(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manifest = {
            "schema_version": 1,
            "suite": "voice",
            "version": "voice-epoch-1",
            "epoch": 1,
            "sample_rate_hz": 48000,
            "channels": 1,
            "sample_format": "pcm_s16le",
            "assets": [],
        }
        self.files = {}
        for asset_id, url, digest in VOICE_ASSETS:
            role = "rir" if asset_id.startswith("rir-") else ("barge_in" if asset_id.startswith("barge-in") else ("downlink_reply" if asset_id.startswith("downlink") else "caller_prompt"))
            path = self.root / f"{asset_id}.wav"
            write_wav(path, np.arange(32, dtype="<i2"))
            self.files[asset_id] = path
            self.manifest["assets"].append({"id": asset_id, "url": url, "sha256": digest, "path": f"{asset_id}.wav", "role": role, "sample_rate_hz": 48000, "channels": 1, "sample_format": "pcm_s16le"})

    def tearDown(self):
        self.temp.cleanup()

    def test_schema_and_deterministic_pilot(self):
        validate_voice_manifest(self.manifest)
        first, second = self.root / "first", self.root / "second"
        stamp_voice(self.manifest, self.files, first)
        stamp_voice(self.manifest, self.files, second)
        self.assertEqual((first / "corpus.json").read_bytes(), (second / "corpus.json").read_bytes())
        for asset_id, _, _ in VOICE_ASSETS:
            self.assertEqual((first / f"{asset_id}.wav").read_bytes(), (second / f"{asset_id}.wav").read_bytes())
        self.assertEqual(json.loads((first / "corpus.json").read_text())["schema_version"], 1)
        self.assertEqual(abs(read_wav(first / "caller-turn-01.wav")[0]), 400)
        self.assertEqual(read_wav(first / "rir-small-room.wav")[0], 0)

    def test_rejects_bad_format_and_digest(self):
        bad = dict(self.manifest)
        bad["channels"] = 2
        with self.assertRaises(ValueError):
            validate_voice_manifest(bad)
        cache = self.root / "cache"
        cache.mkdir()
        digest = "0" * 64
        (cache / digest).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            fetch(cache, ("https://invalid.example/asset", digest))


if __name__ == "__main__":
    unittest.main()
