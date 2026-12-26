"""No package may run code or download anything while it installs. Lockfile hashes do not cover that."""

import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Reviewed, and works without its script. mediasoup's downloaded the worker the flake now pins.
KNOWN = {"node_modules/esbuild", "node_modules/mediasoup"}


class InstallScripts(unittest.TestCase):
    def test_shell_supplies_pinned_sfu_packages(self):
        livekit = Path(os.environ["BENCH_LIVEKIT_CLIENT"])
        modules = Path(os.environ["BENCH_MEDIASOUP_SFU"]) / "node_modules"
        for adapter in ("webrtc-livekit-sfu", "webrtc-mediasoup-sfu"):
            pins = json.loads((ROOT / "adapters" / adapter / "package.json").read_text())["dependencies"]
            for name, version in pins.items():
                with self.subTest(package=name):
                    folder = livekit if name == "livekit-client" else modules / name
                    installed = json.loads((folder / "package.json").read_text())
                    self.assertEqual((installed["name"], installed["version"]), (name, version))

    def test_every_package_turns_them_off(self):
        packages = subprocess.check_output(["git", "ls-files", "*package.json"], cwd=ROOT, text=True).split()
        self.assertTrue(packages)
        for name in packages:
            with self.subTest(package=name):
                folder = (ROOT / name).parent
                if (folder / "bun.lock").exists():
                    # Without this list Bun runs the scripts of hundreds of packages it trusts by default.
                    self.assertEqual(json.loads((ROOT / name).read_text()).get("trustedDependencies"), [])
                else:
                    self.assertIn("ignore-scripts=true", (folder / ".npmrc").read_text().splitlines())
                    lock = json.loads((folder / "package-lock.json").read_text())["packages"]
                    self.assertLessEqual({key for key, entry in lock.items() if entry.get("hasInstallScript")}, KNOWN)


if __name__ == "__main__":
    unittest.main()
