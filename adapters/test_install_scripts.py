"""No package may run code or download anything while it installs. Lockfile hashes do not cover that."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Reviewed, and works without its script. mediasoup's downloaded the worker the flake now pins.
KNOWN = {"node_modules/esbuild", "node_modules/mediasoup"}


class InstallScripts(unittest.TestCase):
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

    def test_install_stamp(self):
        for tool, lock in (("bun", "bun.lock"), ("npm", "package-lock.json")):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in (lock, "package.json", ".npmrc"):
                    (root / name).touch()
                installer = root / tool
                installer.write_text('#!/bin/sh\nmkdir -p node_modules\necho run >> calls\ntest ! -f fail\n')
                installer.chmod(0o755)

                def install():
                    subprocess.run([ROOT / "adapters/install-js", "."], cwd=root, check=True,
                                   env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})

                install()
                install()
                self.assertEqual((root / "calls").read_text().split(), ["run"])
                (root / lock).write_text("changed")
                (root / "fail").touch()
                with self.assertRaises(subprocess.CalledProcessError):
                    install()
                (root / "fail").unlink()
                install()
                (root / "package.json").write_text("stale")
                install()
                self.assertEqual((root / "calls").read_text().split(), ["run"] * 4)


if __name__ == "__main__":
    unittest.main()
