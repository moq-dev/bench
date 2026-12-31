"""Launch one capture's supervisor in fresh namespaces, and prove that it left its inputs alone."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .host import monitor, sample


def runtime_env():
    """Only paths needed by the shipped runtimes and their Nix dependencies."""
    keys = ("PATH", "BENCH_AV_EPOCH", "BENCH_VOICE_EPOCH", "BENCH_MOQ_NATIVE", "BENCH_MOQ_JS_WS", "BENCH_PLAYWRIGHT", "BENCH_LIVEKIT_CLIENT", "BENCH_MEDIASOUP_SFU",
            "BENCH_PULSE_LIB", "PLAYWRIGHT_BROWSERS_PATH", "MEDIASOUP_WORKER_BIN", "LD_LIBRARY_PATH",
            "SSL_CERT_FILE", "NIX_SSL_CERT_FILE", "FONTCONFIG_FILE", "LOCALE_ARCHIVE")
    paths = {key: os.environ[key] for key in keys if key in os.environ}
    return paths | dict(TZ="UTC", LC_ALL="C.UTF-8", NO_COLOR="1", PYTHONNOUSERSITE="1")


@contextmanager
def compiler_trap(directory: Path, runtimes=()):
    """Reject even short or ignored build attempts after the capture tree has exited."""
    broken, ran = directory / "bin", directory / "ran"
    broken.mkdir()
    ran.touch()
    for tool in ("bun", "cargo", "cc", "esbuild", "go", "npm", "npx", "rustc"):
        script = broken / tool
        allow = ""
        if tool == "bun" and tool in runtimes:
            # Bun doubles as the runtime for the prebuilt Voice agent.
            path = shutil.which(tool)
            if path is None:
                raise RuntimeError(f"compiler trap cannot find runtime {tool}")
            bun = shlex.quote(path)
            allow = f'case "$1" in */.tmp/voice-moq-js/agent.js) exec {bun} "$@" ;; esac\n'
        script.write_text(f"#!/bin/sh\n{allow}echo {tool} ran during a capture >> {shlex.quote(str(ran))}\n"
                          f"echo {tool} ran during a capture >&2\nexit 1\n")
        script.chmod(0o755)
        if not os.access(script, os.X_OK):
            raise PermissionError(f"compiler trap is not executable: {script}")
    yield dict(PATH=f"{broken}:{os.environ['PATH']}", ESBUILD_BINARY_PATH=str(broken / "esbuild"))
    # Failed captures already report the trap on stderr. Preserve ChangedInputs
    # in particular so the stamper evicts the entire cache entry.
    if attempts := ran.read_text():
        raise RuntimeError(attempts)


@contextmanager
def clean_env(role_tmp: Path, *, runtimes=()):
    """Give each role its own scratch space and a separately monitored PATH."""
    role_tmp.mkdir(mode=0o700)
    # netns.setup can mount over /run, hiding a trap in the caller's TMPDIR.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, compiler_trap(Path(directory), runtimes) as trap:
        yield runtime_env() | trap | dict.fromkeys(("HOME", "TMPDIR", "XDG_RUNTIME_DIR"), str(role_tmp))


class ChangedInputs(ValueError):
    """Invalidates every duration in the active stamped cache entry."""


def ctimes(source: Path):
    """Read when each input last changed. No adapter can set this time back."""
    return {file: file.lstat().st_ctime_ns for file in source.rglob("*")}


def launch(command, source: Path, evidence: Path, min_idle_pct: float, sample=sample, *,
           keep_failed=False, config=None, relay=None):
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
            options = dict(stdin=subprocess.DEVNULL) if config is None else dict(stdin=subprocess.PIPE, env=runtime_env())
            with subprocess.Popen(command, **options, stderr=log, start_new_session=True) as supervisor:
                try:
                    if config is not None:
                        try:
                            with supervisor.stdin:
                                payload = dict(config, profile_toml=text, runner_dir=str(evidence))
                                supervisor.stdin.write(json.dumps(payload).encode())
                        except BrokenPipeError:
                            # The child exited before consuming its setup. Reap it so
                            # the caller sees the actual exit status and stderr.
                            raise subprocess.CalledProcessError(supervisor.wait(), command) from None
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
            relay = relay or evidence.parent / "relay.log"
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
