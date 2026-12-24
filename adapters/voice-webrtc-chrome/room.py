"""A live synthetic room: speaker tap, room response, near-end speech, microphone.

A private PulseAudio daemon owns one two-channel null device. Chromium plays
into its left channel and records its right, so its own echo canceller sees an
ordinary device pair. One monitor stream captures both channels on one sample
clock. The acoustic delay is therefore an exact number of samples, and the
finished recording proves what the microphone heard.
"""

import ctypes
import os
import subprocess
import time
from pathlib import Path
from threading import Event, Thread

import numpy as np

from grader.audio import RATE, read_wav
from grader.stamp import pilot
from grader.voice.rir import VAD_RMS, convolve_rir, synthesize_echo

BLOCK = RATE // 100
# Playback queue. The acoustic delay bounds it, and what it holds is the slack for a late wakeup.
LEAD_MS = 60
# Mixing may round a sample. Anything more means the loop slipped.
TOLERANCE = 2
MARKER = 8000


class _Spec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class _Attr(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


class Stream:
    """One blocking PCM16 stream in 10 ms blocks."""

    PLAYBACK, RECORD = 1, 2

    def __init__(self, server, direction, device, channels, buffer_ms):
        self._lib = ctypes.CDLL(os.environ["BENCH_PULSE_LIB"] + "/libpulse-simple.so.0")
        self._lib.pa_simple_new.restype = ctypes.c_void_p
        self._channels = channels
        attr = _Attr(2**32 - 1, buffer_ms * RATE // 1000 * 2 * channels, 0, 2**32 - 1, BLOCK * 2 * channels)
        self._error = ctypes.c_int()
        self._handle = ctypes.c_void_p(self._lib.pa_simple_new(
            server.encode(), b"room", direction, device.encode(), b"room", ctypes.byref(_Spec(3, RATE, channels)),
            None, ctypes.byref(attr), ctypes.byref(self._error)))
        self._check(self._handle.value is None)

    def _check(self, failed):
        if failed:
            self._lib.pa_strerror.restype = ctypes.c_char_p
            raise RuntimeError("PulseAudio: " + self._lib.pa_strerror(self._error).decode())

    def read(self):
        data = ctypes.create_string_buffer(BLOCK * 2 * self._channels)
        self._check(self._lib.pa_simple_read(self._handle, data, len(data), ctypes.byref(self._error)) < 0)
        return np.frombuffer(data.raw, "<i2").reshape(BLOCK, self._channels)

    def write(self, samples):
        data = samples.astype("<i2").tobytes()
        self._check(self._lib.pa_simple_write(self._handle, data, len(data), ctypes.byref(self._error)) < 0)


def echo_gain(far, near, rir, delay_ms, enr_db):
    """Return the room gain that the grader's own calibration implies."""
    far, near = far - pilot(len(far)), near - pilot(len(near))
    raw = convolve_rir(far, rir, delay_ms)[:len(far)]
    return float(synthesize_echo(far, rir, delay_ms, near, enr_db) @ raw / (raw @ raw))


class Echo:
    """Stream a signal through the room response one block at a time."""

    def __init__(self, rir, gain, delay):
        self._taps = np.concatenate((np.zeros(delay), rir / 32768 * gain))
        self._size = 1 << (len(self._taps) + BLOCK - 2).bit_length()
        self._spectrum = np.fft.rfft(self._taps, self._size)
        self._past = np.zeros(self._size)

    def push(self, block):
        self._past = np.concatenate((self._past[BLOCK:], block))
        return np.fft.irfft(np.fft.rfft(self._past) * self._spectrum, self._size)[-BLOCK:]


class Room:
    """Run the loop on its own thread from construction until close."""

    def __init__(self, folder, far, near, rir, aec):
        self.near = read_wav(near)
        self.rir = read_wav(rir)
        self.delay_ms = aec["acoustic_delay_ms"]
        # Far-end speech plays alone this long before the caller interrupts it.
        self.far_lead_ms = aec["far_lead_ms"]
        self.gain = echo_gain(read_wav(far), self.near, self.rir, self.delay_ms, aec["enr_db"])
        socket = Path(folder) / "pulse"
        self.server = f"unix:{socket}"
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": "disabled:", "HOME": str(folder), "XDG_RUNTIME_DIR": str(folder), "PULSE_RUNTIME_PATH": str(folder)}
        side = f"rate={RATE} channels=1 channel_map=mono remix=no master_channel_map="
        self._daemon = subprocess.Popen(
            ["pulseaudio", "-n", "--daemonize=no", "--use-pid-file=no", "--exit-idle-time=-1", "--realtime=no",
             "--high-priority=no", "--disable-shm=yes", "--log-level=error",
             "-L", f"module-native-protocol-unix auth-anonymous=1 socket={socket}",
             "-L", f"module-null-sink sink_name=air format=s16le rate={RATE} channels=2 norewinds=yes",
             "-L", f"module-remap-sink sink_name=speaker master=air {side}front-left",
             "-L", f"module-remap-sink sink_name=mouth master=air {side}front-right",
             "-L", f"module-remap-source source_name=microphone master=air.monitor {side}front-right"],
            env=env)
        deadline = time.monotonic() + 10
        while not socket.exists():
            if self._daemon.poll() is not None or time.monotonic() > deadline:
                self.close()
                raise RuntimeError("PulseAudio did not start")
            time.sleep(0.01)
        self.environment = {"PULSE_SERVER": self.server, "PULSE_SINK": "speaker", "PULSE_SOURCE": "microphone",
                            "LD_LIBRARY_PATH": os.environ["BENCH_PULSE_LIB"]}
        self.speaking = Event()
        self.armed = Event()
        self.failure = None
        self.near_origin_ms = None
        self._stop = Event()
        self._tap, self._sent = [], []
        self._ready = Event()
        self._thread = Thread(target=self._guard, daemon=True)
        self._thread.start()
        if not self._ready.wait(10) or self.failure:
            self.close()
            raise self.failure or RuntimeError("the room did not start")

    def _guard(self):
        try:
            self._run()
        except Exception as error:
            self.failure = error
            self._ready.set()
            self.speaking.set()

    def _run(self):
        ear = Stream(self.server, Stream.RECORD, "air.monitor", 2, 10)
        # An idle null device renders seconds ahead. Drain that backlog.
        while True:
            began = time.monotonic()
            for _ in range(10):
                ear.read()
            if time.monotonic() - began > 0.08:
                break
        mouth = Stream(self.server, Stream.PLAYBACK, "mouth", 1, LEAD_MS)
        silence = np.zeros(BLOCK)
        marker = silence.copy()
        marker[0] = MARKER
        for _ in range(LEAD_MS // 10):
            mouth.write(silence)

        # Count samples from here on the device clock. A marker measures how far
        # ahead a written sample lands before anyone listens to the microphone.
        read, starts, lead = 0, [], None
        while read < RATE // 2 or lead is None:
            block = ear.read()
            starts.append(time.monotonic_ns() / 1e6 - (read + BLOCK) / 48)
            if block[:, 1].any():
                lead = read + int(np.abs(block[:, 1]).argmax()) - marked
            if read == RATE // 4:
                marked = read
            mouth.write(marker if read == RATE // 4 else silence)
            read += BLOCK
            if read > 2 * RATE:
                raise RuntimeError("the room lost its timing marker")
        self.start_ms = float(np.median(starts)) + read / 48
        delay = round(self.delay_ms * 48) - lead
        if delay < 0:
            raise RuntimeError(f"the room loop is {-delay / 48:.1f} ms slower than the acoustic delay")
        self.lead = lead
        echo = Echo(self.rir, self.gain, delay)
        near_at = None
        position = 0
        self._ready.set()
        while not self._stop.is_set():
            block = ear.read()
            self._tap.append(block)
            far = block[:, 0]
            out = echo.push(far)
            landing = position + lead
            if self.armed.is_set() and near_at is None and np.sqrt(np.mean(far.astype(float) ** 2)) >= VAD_RMS:
                near_at = position + self.far_lead_ms * 48
                self.near_origin_ms = self.start_ms + near_at / 48
                self.speaking.set()
            if near_at is not None:
                source = np.arange(landing - near_at, landing - near_at + BLOCK)
                valid = (source >= 0) & (source < len(self.near))
                out[valid] += self.near[source[valid]]
            out = np.clip(np.rint(out), -32768, 32767)
            self._sent.append(out)
            mouth.write(out)
            position += BLOCK

    def finish(self):
        """Stop, check the recorded microphone against the loop, and return the rendered far end."""
        self._stop.set()
        self._thread.join(5)
        if self.failure:
            raise self.failure
        heard = np.concatenate(self._tap)
        sent = np.concatenate(self._sent)[:len(heard) - self.lead]
        self.error = int(np.abs(heard[self.lead:, 1] - sent).max())
        if self.error > TOLERANCE:
            raise RuntimeError(f"the room loop slipped: microphone differs by {self.error}")
        return heard[:, 0]

    def close(self):
        if hasattr(self, "_stop"):
            self._stop.set()
        self._daemon.terminate()
        self._daemon.wait()
