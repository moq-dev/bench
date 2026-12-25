"""Adapters are compiled before a run, never during a capture."""

import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from . import __main__ as av
from .build import build
from .matrix import ROWS
from .test_voice import Isolated
from .voice import run as voice


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


@contextmanager
def built(programs):
    """Build the adapters, then break every build tool, so that a capture that compiles fails.

    The host log would miss a build that ends within a second. Threads share the environment, so
    wrap a whole pool of captures, not each one.
    """
    build(programs)
    with tempfile.TemporaryDirectory() as directory:
        broken = Path(directory)
        for tool in ("bun", "cargo", "cc", "esbuild", "go", "npm", "npx", "rustc"):
            script(broken / tool, f"echo {tool} ran during a capture >&2; exit 1")
        # esbuild's launcher reads the path of its program from the environment.
        with (patch.dict(os.environ, PATH=f"{broken}:{os.environ['PATH']}", ESBUILD_BINARY_PATH=str(broken / "esbuild")),
              patch.object(voice, "build", lambda _: None)):
            yield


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
        with (patch.object(voice, "executable", lambda name: program),
              patch.object(voice, "stamp_voice_from_cache", lambda *_: subprocess.run([stamp], check=True))):
            self.check([program], voice.run_voice)

    def test_av(self):
        script(self.root / "grader/stamp", f"echo stamp >> {self.root}/log; exit 1")
        with patch.object(av, "ROOT", self.root):
            self.check([self.root / "adapters" / name / "run" for name in ROWS], av.run)

    def test_a_short_build_fails_a_capture(self):
        # This compiler ends far sooner than the host log's next sample.
        go = script(self.root / "bin/go", f"echo go >> {self.root}/log")
        program = script(self.root / "adapter/run", "exec go build")
        script(program.with_name("build"), "exec go build")
        with patch.dict(os.environ, PATH=f"{go.parent}:{os.environ['PATH']}"):
            with built([program]):
                voice.build([program])
                capture = subprocess.run([program], stderr=subprocess.PIPE, text=True)
            self.assertEqual((capture.returncode, capture.stderr), (1, "go ran during a capture\n"))
            # Only the build before the captures reached the compiler, which works again afterwards.
            self.assertEqual((self.root / "log").read_text(), "go\n")
            subprocess.run([program], check=True)


if __name__ == "__main__":
    unittest.main()
