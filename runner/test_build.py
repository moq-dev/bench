"""Adapters are compiled before a run, never during a capture."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from . import __main__ as av
from . import host
from .build import build
from .matrix import ROWS
from .testing import Folder


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


from .build_test_helpers import built


class SharedBuild(unittest.TestCase):
    def test_site_reuses_installs_until_the_lock_changes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = Path(__file__).resolve().parents[1]
        bun = script(root / "bin/bun", """
set -eu
if [ "$1" = --version ]; then echo 1; exit; fi
test "$1" = install
if [ "$2" = --cwd ]; then cd "$3"; shift 2; fi
test "$2" = --frozen-lockfile
mkdir -p node_modules
cp bun.lock node_modules/version
echo install >> "$BENCH_CACHE_DIR/log"
""")
        env = os.environ | dict(BENCH_CACHE_DIR=str(root), PATH=f"{bun.parent}:{os.environ['PATH']}",
                                PYTHONPATH=str(repo), CI="false")
        left, right = root / "left/site", root / "right/site"
        (left / "scripts").mkdir(parents=True)
        shutil.copy2(repo / "site/scripts/install", left / "scripts")
        (left / "package.json").write_text("{}")
        (left / "bun.lock").write_text("one")
        shutil.copytree(left, right)

        def install(site, **settings):
            subprocess.run([site / "scripts/install"], env=env | settings, check=True)
            return site / "node_modules"

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(install, (left, right))
        self.assertTrue(a.is_symlink() and a.samefile(b))
        self.assertEqual((a.resolve().stat().st_mode & 0o222), 0)
        self.assertEqual((root / "log").read_text(), "install\n")
        (left / "bun.lock").write_text("two")
        self.assertEqual((install(left) / "version").read_text(), "two")
        self.assertEqual((b / "version").read_text(), "one")
        self.assertFalse(install(left, CI="true").is_symlink())
        self.assertFalse(install(left).is_symlink())

    def test_checkouts_share_only_matching_builds(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = Path(__file__).resolve().parents[1]
        name = "voice-websocket-tcp"
        left, right = root / "left", root / "right"
        for path in ("runner/__init__.py", "runner/build_cache.py", "adapters/compile.py",
                     f"adapters/{name}/build", f"adapters/{name}/go.mod", f"adapters/{name}/go.sum"):
            (left / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / path, left / path)
        src = left / "adapters" / name / "main.go"
        src.write_text("one")
        shutil.copytree(left, right)
        go = script(root / "bin/go", """
set -eu
while [ "$1" != -o ]; do shift; done
if [ -e "$BENCH_CACHE_DIR/mutate" ]; then printf four > main.go; fi
cat main.go > "$2"
echo build >> "$BENCH_CACHE_DIR/log"
test ! -e "$BENCH_CACHE_DIR/fail"
""")
        env = os.environ | dict(BENCH_CACHE_DIR=str(root), PATH=f"{go.parent}:{os.environ['PATH']}", PYTHONPATH=str(repo))

        def compile_in(tree):
            subprocess.run([tree / "adapters" / name / "build"], env=env, check=True, capture_output=True)
            return tree / ".tmp" / name

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(compile_in, (left, right))
        self.assertTrue(a.samefile(b))
        self.assertEqual((a.resolve().stat().st_mode & 0o222), 0)
        self.assertEqual((root / "log").read_text(), "build\n")
        src.write_text("two")
        (root / "fail").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            compile_in(left)
        self.assertTrue(a.samefile(b))
        (root / "fail").unlink()
        self.assertEqual(compile_in(left).read_text(), "two")
        self.assertEqual(b.read_text(), "one")
        src.write_text("one")
        self.assertTrue(compile_in(left).samefile(b))
        self.assertEqual((root / "log").read_text().splitlines(), ["build"] * 3)

        # Even a successful compiler must not populate the original key after a concurrent edit.
        src.write_text("three")
        (root / "mutate").touch()
        with self.assertRaises(subprocess.CalledProcessError) as error:
            compile_in(left)
        self.assertIn(b"inputs changed", error.exception.stderr)
        self.assertTrue(a.samefile(b))
        (root / "mutate").unlink()
        src.write_text("three")
        self.assertEqual(compile_in(left).read_text(), "three")


class Build(Folder):
    def check(self, programs, start):
        """Each program is built once, before the inputs are stamped. A failed build stops the run."""
        log = self.root / "log"
        for status, expected in ((0, ["build"] * len(programs) + ["stamp"]), (1, ["build"])):
            log.write_text("")
            for program in programs:
                script(program, "")
                script(program.with_name("build"), f"echo build >> {log}; exit {status}")
            with self.subTest(status=status), self.assertRaises(subprocess.CalledProcessError):
                start(self.root / "output")
            self.assertEqual(log.read_text().split(), expected)

    def test_av(self):
        script(self.root / "grader/stamp", f"echo stamp >> {self.root}/log; exit 1")
        holder = subprocess.Popen(
            [sys.executable, "-c", "import fcntl,sys; lock=open(sys.argv[1], 'a'); fcntl.flock(lock, fcntl.LOCK_EX); print('ready', flush=True); sys.stdin.read()", str(host.LOCK)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.assertEqual(holder.stdout.readline(), "ready\n")
        try:
            with (
                patch.object(av, "ROOT", self.root),
                patch.object(av, "default_cache", return_value=self.root / "cache"),
                patch.object(host, "LOCK", self.root / "lock"),
            ):
                self.check([self.root / "adapters" / name / "run" for name in ROWS], av.run)
        finally:
            holder.stdin.close()
            self.assertEqual(holder.wait(), 0)
        self.assertTrue((self.root / "lock").is_file())

    def test_a_short_build_fails_a_capture(self):
        # This compiler ends far sooner than the host log's next sample.
        go = script(self.root / "bin/go", f"echo go >> {self.root}/log")
        # The adapter ignores the failure, as a shell script without `set -e` does.
        program = script(self.root / "adapter/run", "go build; exit 0")
        script(program.with_name("build"), "exec go build")
        with patch.dict(os.environ, PATH=f"{go.parent}:{os.environ['PATH']}"):
            with self.assertRaisesRegex(RuntimeError, "^go ran during a capture\n$"), built([program]), patch(__name__ + ".build", lambda _: None):
                build([program])
                subprocess.run([program], check=True)
            # Only the build before the captures reached the compiler, which works again afterwards.
            self.assertEqual((self.root / "log").read_text(), "go\n")
            subprocess.run(["go"], check=True)
            self.assertEqual((self.root / "log").read_text(), "go\ngo\n")


if __name__ == "__main__":
    unittest.main()
