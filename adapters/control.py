"""Atomic control-dir announcements shared by Python adapters."""

import json
import time
from pathlib import Path


def publish(path: Path, value=None) -> None:
    """Write one complete JSON announcement and atomically replace its target."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps({} if value is None else value))
    temporary.replace(path)


def await_file(path: Path, process=None, deadline_s: float | None = None) -> dict:
    """Wait for one announcement, optionally failing if its producer times out."""
    path = Path(path)
    deadline = None if deadline_s is None else time.monotonic() + deadline_s
    while not path.exists():
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"endpoint exited with {process.returncode}")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(path)
        time.sleep(0.005)
    return json.loads(path.read_text())


def record_event(path: Path, name: str, stamp: dict) -> None:
    """Append one host-clock event without exposing a partial line to readers."""
    with Path(path).open("a") as events:
        print(json.dumps({"event": name, "monotonic_ms": stamp["monotonic_ms"]}), file=events, flush=True)
