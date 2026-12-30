import json
import os
import tempfile
import unittest
from pathlib import Path

from .bundle import PACKAGES, measure


@unittest.skipUnless(os.environ.get("BENCH_MOQ_SRC"), "Nix bundle inputs are required")
class BundleReport(unittest.TestCase):
    def test_real_packages_and_deterministic_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.json"
            second = Path(tmp) / "second.json"
            measure(first)
            measure(second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            report = json.loads(first.read_text())
            self.assertEqual([item["name"] for item in report["packages"]], list(PACKAGES))
            self.assertTrue(all(item["entry"]["sizes"]["raw"] > 0 for item in report["packages"]))
            self.assertTrue(any(item["name"].startswith("@moq/libav/") for item in report["lazy_assets"]))
            self.assertEqual(report["compression"], {"gzip_level": 9, "brotli_quality": 11})
