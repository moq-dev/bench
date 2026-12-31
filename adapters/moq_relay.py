"""Launch the pinned MoQ tools and observe relay endpoints and payload counters."""

import os
import re
import signal
import subprocess
import time
import json
from urllib.request import urlopen


class Process:
    """One stock binary, observed through the log it writes."""

    def __init__(self, stack, name, work, *command, log):
        self.name, self.path = name, work / f"{name}.log"
        self.output = work / f"{name}.out"
        # A stray MOQ_* setting would change the run without showing in the command.
        env = {key: value for key, value in os.environ.items() if not key.startswith("MOQ_")}
        with self.path.open("wb") as stderr, self.output.open("wb") as out:
            self.child = stack.enter_context(subprocess.Popen(
                list(map(str, command)), stdin=subprocess.DEVNULL, stdout=out, stderr=stderr,
                env={**env, "RUST_LOG": log, "NO_COLOR": "1"}))
        stack.callback(self.stop)
        self.log = stack.enter_context(self.path.open())
        self.lines = []

    def find(self, pattern):
        """Return the first matching log line, waiting for one while the process runs."""
        for line in self.lines:
            if match := re.search(pattern, line):
                return match
        partial = ""
        while True:
            alive = self.child.poll() is None
            while chunk := self.log.readline():
                partial += chunk
                if not partial.endswith("\n"):
                    continue
                self.lines.append(partial)
                partial = ""
                if match := re.search(pattern, self.lines[-1]):
                    return match
            if not alive:
                raise RuntimeError(f"{self.name} exited {self.child.returncode} before logging {pattern!r}\n{self.tail()}")
            time.sleep(0.005)

    def tail(self):
        return "".join(self.path.read_text().splitlines(keepends=True)[-20:])

    def wait(self):
        """Require a clean exit."""
        if self.child.wait():
            raise RuntimeError(f"{self.name} exited {self.child.returncode}\n{self.tail()}")

    def stop(self):
        if self.child.poll() is None:
            self.child.send_signal(signal.SIGKILL)


def egress(metrics):
    """Read the media payload the relay sent its subscribers, which excludes wire overhead."""
    count, = re.findall(r'^moq_relay_bytes_total\{[^}]*role="publisher"[^}]*\} (\d+)$', metrics, re.M)
    if not int(count):
        raise ValueError("no relay egress")
    return int(count)


class Relay(Process):
    """Discover only the services this role needs. The caller's stack reaps even a failed startup."""

    def __init__(self, stack, work, binary, bind, *, web_ip=None, web_bind=None, metrics=True, log="info"):
        command = [binary, "--listen", f"{bind}:0", "--auth-public", "", "--listen-tls-generate", web_ip or "localhost"]
        if web_ip or web_bind:
            command += ["--web-http-listen", f"{web_bind or '127.0.0.1'}:0"]
        if metrics:
            command += ["--internal-listen", "127.0.0.1:0"]
        super().__init__(stack, "relay", work, *command, log=log)
        self.address = self.listener("quic")
        self.port = int(self.address.rpartition(":")[2])
        self.metrics = self.listener("internal") if metrics else None
        self.web_port = int(self.listener("http").rpartition(":")[2]) if (web_ip or web_bind) else None
        if web_ip:
            with urlopen(f"http://{self.listener('http')}/certificate.sha256") as response:
                self.pin = response.read().decode().strip()

    def listener(self, kind):
        return self.find(rf'listening addr=(\S+) kind="{kind}"')[1]

    def metrics_bytes(self):
        if not self.metrics:
            raise ValueError("relay metrics disabled")
        with urlopen(f"http://{self.metrics}/metrics") as response:
            return egress(response.read().decode())

    def websocket_sessions(self):
        """Return the relay's live accepted WebSocket sessions from its stock ops endpoint."""
        if not self.metrics:
            raise ValueError("relay sessions require the internal listener")
        with urlopen(f"http://{self.metrics}/sessions") as response:
            sessions = json.load(response).get("sessions")
        if not isinstance(sessions, list):
            raise ValueError("relay /sessions did not return a session list")
        websocket = [session for session in sessions
                     if isinstance(session, dict) and session.get("transport") == "websocket"]
        if not websocket:
            raise ValueError("relay /sessions reported no accepted WebSocket session")
        return websocket
