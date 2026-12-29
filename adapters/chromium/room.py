"""A live sound card for browser AEC: speaker tap -> room response -> microphone.

PulseAudio's pipe devices are paced by this process, so the speaker and the
microphone share one 48 kHz clock and the acoustic delay is exact to the sample.
Commands arrive on stdin. Each reply is one JSON line on stdout.
"""

import fcntl
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from grader.audio import read_wav, write_wav
from grader.stamp import pilot
from grader.voice.rir import VAD_RMS, convolve_rir, synthesize_echo

STEP = 480
PERIOD_NS = 10_000_000
# Pipe lengths are bytes, while STEP is samples. PulseAudio refills unevenly, so keep 40 ms in hand.
BLOCK_BYTES = 2 * STEP
CUSHION = 4 * BLOCK_BYTES


def echo_gain(near, reply, rir, delay_ms, enr_db):
    """Return the room gain that meets the profile's echo-to-near-end ratio on the reference reply.

    The grader calibrates its reference echo from the unstamped speech, so the pinned clips give the
    same gain before the call starts.
    """
    near, reply = (clip.astype(np.int32) - pilot(len(clip)) for clip in (near, reply))
    near = np.pad(near, (0, max(0, len(reply) - len(near))))
    raw = convolve_rir(reply, rir, delay_ms)[:len(reply)]
    peak = int(np.abs(raw).argmax())
    return float(synthesize_echo(reply, rir, delay_ms, near, enr_db)[peak] / raw[peak])


def impulse(rir, delay_ms, gain):
    """Return the room response as filter taps, starting with the acoustic delay."""
    return np.pad(rir / 32768 * gain, (round(delay_ms * 48), 0)).astype("<f4")


def reply(**values):
    print(json.dumps(values), flush=True)


class Room:
    """Overlap-add the room response into the microphone's future."""

    def __init__(self, taps):
        self.size = 1 << (STEP + len(taps) - 1).bit_length()
        self.response = np.fft.rfft(taps, self.size)
        self.pending = np.zeros(self.size)

    def render(self, block):
        """Add a block that starts playing now and return the echo heard while it plays."""
        self.pending += np.fft.irfft(np.fft.rfft(block, self.size) * self.response, self.size)
        heard = self.pending[:STEP].copy()
        self.pending = np.append(self.pending[STEP:], np.zeros(STEP))
        return heard


def pipe(path):
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    # Default pipes could add 680 ms of latency.
    fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, 2 * 4096)
    return fd


def consume_speaker_block(queued):
    """Take one 10 ms speaker block and leave later samples queued."""
    if len(queued) < BLOCK_BYTES:
        return None, queued
    return np.frombuffer(queued[:BLOCK_BYTES], "<i2"), queued[BLOCK_BYTES:]


def main():
    config = json.loads(Path(sys.argv[1]).read_text())
    near = read_wav(config["uplink"])
    near = np.pad(near, (0, -len(near) % STEP)).reshape(-1, STEP)
    room = Room(np.fromfile(config["impulse"], "<f4"))
    # Pulse socket paths are limited to 108 bytes.
    with tempfile.TemporaryDirectory(prefix="bench-") as directory:
        shape = "format=s16le rate=48000 channels=1"
        daemon = subprocess.Popen(
            ["pulseaudio", "-n", "--daemonize=no", "--use-pid-file=no", "--exit-idle-time=-1", "--log-target=stderr",
             "-L", f"module-pipe-sink sink_name=speaker file={directory}/speaker {shape}",
             "-L", f"module-pipe-source source_name=microphone file={directory}/microphone {shape}",
             # Modules load in order, so the socket appears once both devices exist.
             "-L", f"module-native-protocol-unix auth-anonymous=1 socket={directory}/native"],
            env={**os.environ, "HOME": directory, "XDG_RUNTIME_DIR": directory}, stdout=sys.stderr)
        try:
            deadline = time.monotonic() + 10
            while not Path(directory, "native").exists():
                if daemon.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("PulseAudio did not start")
                time.sleep(0.01)
            speaker, microphone = pipe(f"{directory}/speaker"), pipe(f"{directory}/microphone")
            reply(server=f"unix:{directory}/native")
            run(config, near, room, speaker, microphone, daemon)
        finally:
            daemon.kill()
            daemon.wait()


def run(config, near, room, speaker, microphone, daemon):
    start = time.monotonic_ns()
    rendered = []
    echo = np.zeros(STEP)
    queued = b""
    playing = False
    armed = False
    spoken = None
    while daemon.poll() is None:
        now = start + len(rendered) * PERIOD_NS
        time.sleep(max(0, now - time.monotonic_ns()) / 1e9)
        # The microphone hands over the 10 ms it just finished capturing.
        block = echo
        if spoken is not None and 0 <= (index := len(rendered) - 1 - spoken) < len(near):
            block = block + near[index]
        try:
            os.write(microphone, np.clip(np.rint(block), -32768, 32767).astype("<i2").tobytes())
        except BlockingIOError:
            if spoken is not None:
                raise RuntimeError("the browser stopped reading the microphone") from None
            # PulseAudio ignores the pipe until the browser opens the microphone.
            os.read(microphone, 1 << 16)
        try:
            queued += os.read(speaker, CUSHION + BLOCK_BYTES - len(queued))
        except BlockingIOError:
            pass
        block = np.zeros(STEP, "<i2")
        playing = playing or len(queued) >= CUSHION
        if playing:
            # The room clock, timestamps, and overlap-add response all advance in 10 ms steps.
            next_block, queued = consume_speaker_block(queued)
            if next_block is not None:
                block = next_block
            elif spoken is not None:
                raise RuntimeError("the speaker ran dry")
            else:
                playing = False
        if armed and spoken is None and np.sqrt(np.mean(block.astype(float) ** 2)) >= VAD_RMS:
            # The caller talks over the reply after the epoch's locked lead.
            spoken = len(rendered) + config["metadata"]["far_lead_ms"] * 1_000_000 // PERIOD_NS
            reply(origin=(start + spoken * PERIOD_NS) / 1e6)
        rendered.append(block)
        echo = room.render(block)
        if not select.select([sys.stdin], [], [], 0)[0]:
            continue
        command = sys.stdin.readline().strip()
        if command == "interrupt":
            armed = True
        elif command == "stop":
            write_wav(Path(config["output_dir"]) / "downlink.wav", np.concatenate(rendered))
            # The room keeps feeding the microphone until the caller hangs up, which may starve the speaker.
            armed, spoken = False, None
            reply(audio=[{"sample": index * STEP, "capture_ms": (start + index * PERIOD_NS) / 1e6}
                         for index in range(len(rendered))])
        elif not command:
            return
        else:
            raise ValueError(f"unknown command {command!r}")
    raise RuntimeError("PulseAudio exited")


if __name__ == "__main__":
    main()
