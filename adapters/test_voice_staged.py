"""Run the staged Voice epoch's agents on real networks before anything measures it.

`BENCH_VOICE_EPOCH` selects the epoch for the whole process, so `quest.toml` runs this apart from the adapters' own tests.
"""

import json
import unittest

from adapters.voice_live import Live
from grader.voice import registry
from runner.voice.matrix import VOICE_ROWS, VoiceCell

QUEUED = tuple(name for name, row in VOICE_ROWS.items() if not row.browser_agent)
BLACKOUT = "blackout-1500-mid"


@unittest.skipIf(registry.STAGED is None, "no Voice epoch is staged")
class Staged(Live):
    MAX_CAPTURE_CONCURRENCY = 4
    CELLS = (*(VoiceCell(name, "clean") for name in (*QUEUED, "webrtc-chrome-default")), VoiceCell("ws-opus", BLACKOUT))
    # The MoQ JS agent is a Bun process.
    RUNTIMES = ("bun",)

    @classmethod
    def setUpClass(cls):
        if registry.SELECTED.number != registry.STAGED:
            raise ValueError(f"set {registry.VARIABLE}={registry.STAGED}")
        super().setUpClass()

    def test_agents_log_receipts_and_no_playout(self):
        def check(folder, manifest, _):
            log = json.loads((folder / "timestamps.json").read_text())
            browser = VOICE_ROWS[manifest["adapter"]].browser_agent
            self.assertEqual(("audio" in log, "received" in log), (browser, not browser))
            for way in ("uplink", "downlink"):
                self.track(folder, way)

        self.each("clean", check)

    def test_a_stall_queues_speech_that_already_arrived(self):
        def check(folder, _, report):
            lost, restored = report["raw"]["phase_evidence"]
            clock = self.agent_clock(folder)
            # TCP delivers what the blackout held back at once, and the agent still listens at 48 kHz.
            self.assertGreater((clock.heard - clock.received).max(), (restored["requested_ms"] - lost["timestamp_ms"]) / 2)
            self.track(folder, "uplink")

        self.each(BLACKOUT, check)


if __name__ == "__main__":
    unittest.main()
