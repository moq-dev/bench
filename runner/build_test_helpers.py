"""Build isolation helper shared by adapter tests without loading the A/V matrix."""

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from .supervisor import compiler_trap
from .build import build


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
    with (tempfile.TemporaryDirectory() as directory, compiler_trap(Path(directory), runtimes) as trap,
          patch.dict(os.environ, trap), patch("runner.voice.run.build", lambda _: None)):
        yield

