"""Drive a Voice adapter through the real two-netns runner on synthetic speech.

Nothing here is scored: the tests check transport, evidence and impairment
without the corpus download or the speech recognizer. The runner's Clean gate
judges speech quality, which a busy host would fail here.
"""

import json
import shutil
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import numpy as np

from adapters.live_slots import live_slot, pool_size
from grader.audio import RATE, VOICE_PILOT, pilot, read_wav, write_wav
from grader.stamp import VOICE_ROLES
from grader.voice.report import EVIDENCE
from grader.voice.clock import _alignment, _clock, agent_clock, playout_floor
from runner import netns
from runner.build_test_helpers import built
from runner.test_voice import Isolated, blame_host, fixture_inputs, good_report, graded_by, idle_sample
from runner.voice import run
from runner.voice.matrix import AEC, POLICY, VoiceCell, scenario_policy

# The utterance must outlast the 5 s address rotation.
UTTERANCE_S = 6.5
ROOM = VOICE_ROLES[AEC["rir_asset_id"]][1]


def utterance_s(profile):
    policy = scenario_policy(profile)
    if policy["kind"] in ("clean", "cold-connect", "downlink-blackout"):
        return 2.5
    if policy.get("placement") == "mid":
        # The mid-turn loss ends at 3 s. Keep a full second of recovery.
        return 4
    return UTTERANCE_S


def synthetic_corpus(cache, source, profile, reply_s):
    """Write syllable-like noise bursts under the pinned asset IDs."""
    source.mkdir()
    noise = np.random.default_rng(3)
    assets = []
    pilot_config = {**VOICE_PILOT, "pilot_chip_samples": POLICY.get("pilot_chip_samples", 8)}
    pilot_config["pilot_chip_rate_hz"] = RATE / pilot_config["pilot_chip_samples"]
    for asset_id, seconds in ((POLICY["uplink_asset_id"], utterance_s(profile)), (POLICY["downlink_asset_id"], reply_s)):
        count = int(seconds * RATE)
        syllables = np.abs(np.sin(np.arange(count) * np.pi * 3 / RATE))
        speech = np.convolve(noise.normal(0, 9000, count), np.hanning(24) / 12, "same") * syllables
        path = VOICE_ROLES[asset_id][1]
        write_wav(source / path, np.clip(speech + pilot(count, pilot_config), -32768, 32767))
        assets.append({"id": asset_id, "path": path})
    # It ends on its last reflection, like the pinned rooms. A voice codec would not send silence after it.
    rir = np.zeros(2401)
    rir[[24, 900, 2400]] = 16000, 5000, 2000
    write_wav(source / ROOM, rir)
    assets.append({"id": AEC["rir_asset_id"], "path": ROOM})
    (source / "corpus.json").write_text(json.dumps({"assets": assets, **pilot_config}))


def keep_capture(source, work, destination):
    """Stand in for the grader, keeping the captures for assertions."""
    shutil.copytree(work, destination, ignore=shutil.ignore_patterns("evidence"))
    shutil.copytree(source, destination / "source")
    report = good_report(json.loads((work / "metadata.json").read_text())["scenario"])
    (destination / "report.json").write_text(json.dumps(report))
    for name in EVIDENCE[1:]:
        (destination / name).write_bytes(b"test-only")
    # The runner moves its own evidence in after grading.
    for name in ("adapter.json", "backend.json", "wire_bytes_series.jsonl", "impairment.report.json", "presentation.json"):
        (destination / name).unlink()


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(Isolated):
    SLOT_POOL = "browser"
    MAX_CAPTURE_CONCURRENCY = 8
    # Cells to capture once for the whole class. Tests may also run their own with `run_cells`.
    CELLS = ()
    # At real-time WebRTC playout, 5.5 s remain after the 500 ms lead and 2 s blackout.
    REPLY_S = 8
    # Build tools that the adapter also runs its shipped code with.
    RUNTIMES = ()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if cls.CELLS:
            cls.folders = cls.capture(Path(cls.enterClassContext(tempfile.TemporaryDirectory())), cls.CELLS)

    @classmethod
    @graded_by(keep_capture)
    # Unscored runs may share the host with each other and with real benchmarks.
    @patch.object(netns, "STEP_LATE_MS", 1000)
    @patch.multiple(run, VOICE_SEEDS=(1,), exclusive=nullcontext, sample=idle_sample)
    def capture(cls, root, cells):
        """Run each cell once and return its evidence directory by cell."""
        # Each cell has its own namespaces, so a one-cell matrix per thread runs them together.
        thread = threading.local()

        def run_cell(cell):
            thread.cell = cell
            output = root / cell.adapter / cell.profile
            with live_slot(pool=cls.SLOT_POOL), blame_host():
                try:
                    run.run_voice(output, adapter=cell.adapter)
                except Exception as error:
                    error.add_note(str(cell))
                    raise
            return output / cell.path / "1"

        def stamp(cache, source):
            synthetic_corpus(cache, source, thread.cell.profile, cls.REPLY_S)

        with (built({run.VOICE_ROWS[cell.adapter].executable for cell in cells}, cls.RUNTIMES),
              patch.multiple(run, voice_matrix=lambda: [thread.cell],
                             voice_inputs=fixture_inputs(stamp)),
              ThreadPoolExecutor(min(len(cells), pool_size(cls.SLOT_POOL), cls.MAX_CAPTURE_CONCURRENCY)) as pool):
            return dict(zip(cells, pool.map(run_cell, cells)))

    def run_cells(self, adapter, *profiles):
        """Run each profile once, inside a `judged` test, and return its evidence directory by name."""
        folders = self.capture(self.root, [VoiceCell(adapter, profile) for profile in profiles])
        self.calls += folders.values()
        return {cell.profile: folder for cell, folder in folders.items()}

    def each(self, profile, check):
        """Check the evidence directory, manifest and impairment report of every class cell on this profile."""
        cells = [cell for cell in self.CELLS if cell.profile == profile]
        self.assertTrue(cells)
        for cell in cells:
            folder = self.folders[cell]
            with self.subTest(row=cell.adapter), blame_host([folder]):
                check(folder, self.manifest(folder), self.impairment(folder))

    def manifest(self, folder):
        return json.loads((folder / "adapter.json").read_text())

    def impairment(self, folder):
        return json.loads((folder / "impairment.report.json").read_text())

    def agent_clock(self, folder):
        return agent_clock(folder / "timestamps.json", len(read_wav(folder / "audio.wav")), playout_floor(self.manifest(folder)))

    def track(self, folder, capture):
        """Return each 10 ms source step's latency, or None where it was lost."""
        name, asset = {
            "uplink": ("audio.wav", POLICY["uplink_asset_id"]),
            "downlink": ("downlink.wav", POLICY["downlink_asset_id"]),
        }[capture]
        reference, captured = read_wav(folder / "source" / VOICE_ROLES[asset][1]), read_wav(folder / name)
        corpus = json.loads((folder / "source/corpus.json").read_text())
        clock = (self.agent_clock(folder).heard if capture == "uplink"
                 else _clock(folder / "downlink_timestamps.json", len(captured))[0])
        _, latency = _alignment(reference, captured, clock, corpus)
        matched = [value for value in latency if value is not None]
        self.assertTrue(matched)
        # Shared clocks put every match after its source.
        self.assertGreater(min(matched), 0)
        return latency

    def assert_p2p_signaling(self, manifest, *addresses):
        """Each HTTP exchange must be visible on both ends of the same TCP connection."""
        caller, agent = manifest["signaling"], manifest["agent"]["signaling"]
        self.assertEqual([s["local"].split(":")[0] for s in caller], list(addresses))
        self.assertEqual([s["remote"] for s in caller], [manifest["hop"]["remote"]] * len(addresses))
        self.assertEqual([(s["local"], s["remote"]) for s in caller], [(s["remote"], s["local"]) for s in agent])
        for sockets in (caller, agent):
            times = [s["monotonic_ms"] for s in sockets]
            self.assertEqual(times, sorted(times))

    def assert_cold(self, folder, rtt_ms):
        """The caller talks through the handshake, so its first words are lost."""
        latency = self.track(folder, "uplink")
        first = next(index for index, value in enumerate(latency) if value is not None)
        # ICE and DTLS each wait a round trip before media may leave.
        self.assertGreaterEqual(first * 10, 2 * rtt_ms)

    def assert_rebound(self, folder):
        self.assertEqual(self.impairment(folder)["rebinds"], 1)
        manifest = self.manifest(folder)
        first, *_, last = manifest["agent"]["peer_history"]
        self.assertTrue(first.startswith("10.231.0.1:"))
        self.assertTrue(last.startswith("10.231.0.3:"))
        self.assertEqual(manifest["hop"]["local"], last)
        # The reply starts after the call recovers.
        self.track(folder, "downlink")
