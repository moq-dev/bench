"""Adapters are compiled before a run, never during a capture."""

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from . import __main__ as av
from .build import build
from .matrix import ROWS
from .test_voice import Isolated
from .voice import run as voice
from .voice.matrix import VoiceRow


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


@contextmanager
def built(programs, runtimes=()):
    """Build the adapters, then break every build tool, so that a capture that compiles fails.

    The host log would miss a build that ends within a second, and an adapter may ignore a failed
    build and start the program it already has, so each broken tool records that it ran. Threads
    share the environment, so wrap a whole pool of captures, not each one. `runtimes` names the
    tools an adapter also runs its shipped code with, which stay usable.
    """
    build(programs)
    with tempfile.TemporaryDirectory() as directory:
        broken, ran = Path(directory) / "bin", Path(directory) / "ran"
        ran.touch()
        for tool in {"bun", "cargo", "cc", "esbuild", "go", "npm", "npx", "rustc"}:
            allow = ""
            if tool in runtimes:
                # Bun is both the Voice runtime and the bundler. Only the built agent may run.
                allow = f'case "$1" in */.tmp/voice-moq-js/agent.js) exec {shlex.quote(shutil.which(tool))} "$@" ;; esac\n'
            script(broken / tool, allow + f"echo {tool} ran during a capture | tee -a {ran} >&2; exit 1")
        # esbuild's launcher reads the path of its program from the environment.
        with (patch.dict(os.environ, PATH=f"{broken}:{os.environ['PATH']}", ESBUILD_BINARY_PATH=str(broken / "esbuild")),
              patch.object(voice, "build", lambda _: None)):
            yield
        if ran.read_text():
            raise AssertionError(ran.read_text())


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


class Build(Isolated):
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

    def test_voice(self):
        # Rows that share a program share its build.
        program, stamp = self.root / "adapter/run", script(self.root / "stamp", f"echo stamp >> {self.root}/log; exit 1")
        with (patch.object(VoiceRow, "executable", program),
              patch.object(voice, "voice_inputs", lambda *_: subprocess.run([stamp], check=True))):
            self.check([program], voice.run_voice)

    def test_av(self):
        script(self.root / "grader/stamp", f"echo stamp >> {self.root}/log; exit 1")
        with patch.object(av, "ROOT", self.root), patch.object(av, "default_cache", return_value=self.root / "cache"):
            self.check([self.root / "adapters" / name / "run" for name in ROWS], av.run)

    def test_a_short_build_fails_a_capture(self):
        # This compiler ends far sooner than the host log's next sample.
        go = script(self.root / "bin/go", f"echo go >> {self.root}/log")
        # The adapter ignores the failure, as a shell script without `set -e` does.
        program = script(self.root / "adapter/run", "go build; exit 0")
        script(program.with_name("build"), "exec go build")
        with patch.dict(os.environ, PATH=f"{go.parent}:{os.environ['PATH']}"):
            with self.assertRaisesRegex(AssertionError, "^go ran during a capture\n$"), built([program]):
                voice.build([program])
                subprocess.run([program], check=True)
            # Only the build before the captures reached the compiler, which works again afterwards.
            self.assertEqual((self.root / "log").read_text(), "go\n")
            subprocess.run(["go"], check=True)
            self.assertEqual((self.root / "log").read_text(), "go\ngo\n")


if __name__ == "__main__":
    unittest.main()
