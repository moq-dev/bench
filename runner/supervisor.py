"""Launch one capture's supervisor in fresh namespaces, and prove that it left its inputs alone."""

import os
import shutil
import signal
import subprocess
import sys
from contextlib import ExitStack, nullcontext, suppress
from pathlib import Path

from .host import monitor, sample
from .netns import hold_interrupts, orphan_guard


def ctimes(source: Path):
    """Read when each input last changed. No adapter can set this time back."""
    return {file: file.stat().st_ctime_ns for file in source.rglob("*")}


def kill_group(pid):
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def launch(command, source: Path, evidence: Path, min_idle_pct: float, sample=sample, *, keep_failed=False):
    """Run a capture to its end, log the host beside its profile, and refuse a changed input."""
    profile = evidence / "profile.toml"
    before, text = ctimes(source), profile.read_text()
    with (evidence / "stderr.log").open("w+b") if keep_failed else nullcontext() as log:
        try:
            with ExitStack() as cleanup:
                # Register both kill and wait before delivering an interrupt caught during spawn.
                with hold_interrupts():
                    capture = cleanup.enter_context(subprocess.Popen(
                        orphan_guard(command), stdin=subprocess.DEVNULL, stderr=log, start_new_session=True))
                    cleanup.callback(kill_group, capture.pid)
                monitor(capture, evidence / "host.jsonl", min_idle_pct, sample)
        except BaseException:
            if log is not None:
                log.seek(0)
                shutil.copyfileobj(log, sys.stderr.buffer)
            raise
    # Never grade against a reference that changed during capture.
    if ctimes(source) != before:
        raise ValueError("adapter changed the stamped reference")
    if profile.read_text() != text:
        raise ValueError("changed impairment profile")
