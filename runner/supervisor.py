"""Launch one capture's supervisor in fresh namespaces, and prove that it left its inputs alone."""

import os
import signal
import subprocess
from pathlib import Path

from .host import monitor, sample


def ctimes(source: Path):
    """Read when each input last changed. No adapter can set this time back."""
    return {file: file.stat().st_ctime_ns for file in source.rglob("*")}


def launch(command, source: Path, evidence: Path, min_idle_pct: float, sample=sample):
    """Run a capture to its end, log the host beside its profile, and refuse a changed input."""
    profile = evidence / "profile.toml"
    before, text = ctimes(source), profile.read_text()
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True) as supervisor:
        try:
            monitor(supervisor, evidence / "host.jsonl", min_idle_pct, sample)
        finally:
            # Also reap both roles if startup or capture failed.
            try:
                os.killpg(supervisor.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    # Never grade against a reference that changed during capture.
    if ctimes(source) != before:
        raise ValueError("adapter changed the stamped reference")
    if profile.read_text() != text:
        raise ValueError("changed impairment profile")
