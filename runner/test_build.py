"""Adapters are compiled before a run, never during a capture."""

import subprocess
import unittest
from unittest.mock import patch

from . import __main__ as av
from .matrix import ROWS
from .test_voice import Isolated
from .voice import run as voice

def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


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


if __name__ == "__main__":
    unittest.main()
