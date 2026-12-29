"""Launch one capture's supervisor in fresh namespaces, and prove that it left its inputs alone."""

import os
import shutil
import signal
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

from .host import monitor, sample


class ChangedInputs(ValueError):
    """Invalidates every duration in the active stamped cache entry."""


def ctimes(source: Path):
    """Read when each input last changed. No adapter can set this time back."""
    return {file: file.lstat().st_ctime_ns for file in source.rglob("*")}


def launch(command, source: Path, evidence: Path, min_idle_pct: float, sample=sample, *, keep_failed=False):
    """Run a capture to its end, log the host beside its profile, and refuse a changed input."""
    profile = evidence / "profile.toml"
    before, text = ctimes(source), profile.read_text()

    def verify_inputs():
        try:
            if ctimes(source) != before:
                raise ChangedInputs("adapter changed the stamped reference")
            if profile.read_text() != text:
                raise ChangedInputs("changed impairment profile")
        except OSError as error:
            raise ChangedInputs("capture inputs became unreadable") from error

    with (evidence / "stderr.log").open("w+b") if keep_failed else nullcontext() as log:
        try:
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stderr=log, start_new_session=True) as supervisor:
                try:
                    monitor(supervisor, evidence / "host.jsonl", min_idle_pct, sample)
                finally:
                    # Also reap both roles if startup or capture failed.
                    try:
                        os.killpg(supervisor.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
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
        finally:
            # Inspect even a failed or contended capture after the supervisor is gone.
            verify_inputs()
