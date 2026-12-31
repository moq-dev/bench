import json
import os
import tempfile
import unittest
from pathlib import Path

from .bundle import PACKAGES, assert_workers_captured, discover_worklets, measure


class WorkletDiscovery(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.importer = self.root / "node_modules/@moq/watch/src/audio/decoder.ts"
        self.importer.parent.mkdir(parents=True)
        self.importer.write_text('import Render from "./render-worklet.ts?worklet";\n')
        (self.importer.parent / "render-worklet.ts").write_text("export default 1;\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_resolves_external_worklet(self):
        metadata = {
            "inputs": {
                "node_modules/@moq/watch/src/audio/decoder.ts": {
                    "imports": [{"path": "./render-worklet.ts?worklet", "external": True}]
                }
            }
        }
        self.assertEqual(
            discover_worklets(metadata, self.root),
            {"render-worklet": self.importer.parent / "render-worklet.ts"},
        )

    def test_fails_on_unresolvable_worklet(self):
        metadata = {
            "inputs": {
                "node_modules/@moq/watch/src/audio/decoder.ts": {
                    "imports": [{"path": "./missing.ts?worklet", "external": True}]
                }
            }
        }
        with self.assertRaisesRegex(RuntimeError, "unresolvable worklet import"):
            discover_worklets(metadata, self.root)

    def test_fails_on_uncaptured_worker_url(self):
        self.importer.write_text(
            'import Render from "./render-worklet.ts?worklet";\n'
            "const worker = new Worker(new URL('./worker.ts', import.meta.url));\n"
        )
        metadata = {
            "inputs": {
                "node_modules/@moq/watch/src/audio/decoder.ts": {
                    "imports": [{"path": "./render-worklet.ts?worklet", "external": True}]
                }
            }
        }
        with self.assertRaisesRegex(RuntimeError, "uncaptured new Worker"):
            assert_workers_captured(metadata, self.root, discover_worklets(metadata, self.root))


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
            worklets = [item for item in report["lazy_assets"] if item["name"].startswith("worklet/")]
            self.assertEqual([item["name"] for item in worklets], sorted(item["name"] for item in worklets))
            self.assertTrue({
                "worklet/capture-worker.js",
                "worklet/capture-worklet.js",
                "worklet/render-worklet.js",
            } <= {item["name"] for item in worklets})
            for item in worklets:
                self.assertTrue(all(item["sizes"][key] > 0 for key in ("raw", "gzip", "brotli")))
            self.assertEqual(report["compression"], {"gzip_level": 9, "brotli_quality": 11})
