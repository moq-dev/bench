"""Launch one capture's supervisor in fresh namespaces, and prove that it left its inputs alone."""

import os
import shutil
import signal
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

from .host import ContendedHost, monitor, sample, wait_for_quiet


def ctimes(source: Path):
    """Read when each input last changed. No adapter can set this time back."""
    return {file: file.stat().st_ctime_ns for file in source.rglob("*")}


def launch(command, source: Path, evidence: Path, min_idle_pct: float, sample=sample, *, keep_failed=False):
    """Run a capture to its end, log the host beside its profile, and refuse a changed input."""
    profile = evidence / "profile.toml"
    before, text = ctimes(source), profile.read_text()

    def verify_inputs():
        if ctimes(source) != before:
            raise ValueError("adapter changed the stamped reference")
        if profile.read_text() != text:
            raise ValueError("changed impairment profile")

    with (evidence / "stderr.log").open("w+b") if keep_failed else nullcontext() as log:
        try:
            contention = None
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stderr=log, start_new_session=True) as supervisor:
                try:
                    monitor(supervisor, evidence / "host.jsonl", min_idle_pct, sample)
                except ContendedHost as error:
                    verify_inputs()
                    contention = error
                finally:
                    # Also reap both roles if startup or capture failed.
                    try:
                        os.killpg(supervisor.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if contention is not None:
                wait_for_quiet(min_idle_pct)
                raise contention
        except BaseException:
            # The relay's adapter can be SIGKILLed when the other role fails.
            # Report its log here, before the runner discards the capture.
            relay = evidence.parent / "relay.log"
            if relay.is_file():
                with relay.open("rb") as stream:
                    shutil.copyfileobj(stream, log if log is not None else sys.stderr.buffer)
            if log is not None:
                log.seek(0)
                shutil.copyfileobj(log, sys.stderr.buffer)
            raise
    # Never grade against a reference that changed during capture.
    verify_inputs()
