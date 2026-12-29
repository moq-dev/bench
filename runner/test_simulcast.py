"""Ladder evidence: legitimate dormancy passes, collapsed ladders do not."""

import copy
import unittest
from dataclasses import replace
from itertools import combinations

from . import simulcast
from .matrix import POLICY, Cell

CLEAN = Cell("webrtc-livekit-sfu", "bufferbloat", "clean", "sender")
SENDER = Cell("webrtc-livekit-sfu", "livetok-parity", "low-bw", "sender")
DEEP = Cell("webrtc-mediasoup-sfu", "bufferbloat", "cellular-deep", "sender")
RECEIVER = Cell("webrtc-mediasoup-sfu", "livetok-parity", "low-bw", "receiver")
RELAY_CLEAN = Cell("moq-js-relay", "bufferbloat", "clean", "sender")
RELAY = Cell("moq-native-relay", "livetok-parity", "low-bw", "receiver")


def sfu(sending=3):
    """Observations with the lowest rungs sending and the rest bandwidth limited."""
    rids = ["q", "h", "f"]
    layers = []
    for index, rid in enumerate(rids):
        layer = dict(rid=rid, active=True, frames_sent=0, bytes_sent=0, quality_limitation_reason="bandwidth",
                     quality_limitation_durations=dict(bandwidth=9.5, cpu=0, none=0.5, other=0))
        if index < sending:
            layer.update(codec="video/h264", frames_sent=300, bytes_sent=90000, encoder="OpenH264",
                         frame_width=320 << index, frame_height=180 << index)
        layers.append(layer)
    return dict(
        encodings=[dict(rid=rid, active=True, scale_resolution_down_by=scale) for rid, scale in zip(rids, (4, 2, 1))],
        sdp_rids=list(rids), sdp_video_codecs=["h264"], sfu_rids=list(rids), layers=layers)


def relay(*active):
    return dict(
        catalog_renditions=[dict(name=name, codec="avc1.42c01f", width=width, height=height)
                            for name, width, height in (("180p", 320, 180), ("360p", 640, 360), ("720p", 1280, 720))],
        active_renditions=[dict(name=name, frames_sent=300, bytes_sent=90000) for name in active])


def reports():
    seconds = POLICY["warmup_s"] + POLICY["duration_s"]["clean"]
    return [dict(renditions={name: dict(frames=300 * second // seconds) for name in ("180p", "360p", "720p")})
            for second in range(1, seconds + 1)]


class Simulcast(unittest.TestCase):
    def reject(self, cell, key, observed, reason, *path, value):
        """Apply one change to otherwise valid evidence and expect it to void the run."""
        with self.subTest(path=path, value=value, cell=cell):
            simulcast.verify(cell, {key: observed})
            broken = target = copy.deepcopy(observed)
            for step in path[:-1]:
                target = target[step]
            target[path[-1]] = value
            with self.assertRaisesRegex(ValueError, reason):
                simulcast.verify(cell, {key: broken})

    def test_full_ladder(self):
        for cell in (CLEAN, SENDER, RECEIVER):
            simulcast.verify(cell, {"simulcast": sfu()})
        shuffled = sfu(2)
        shuffled["layers"].reverse()
        simulcast.verify(SENDER, {"simulcast": shuffled})

    def test_dormant_top_rungs(self):
        for sending in (1, 2):
            for cell in (SENDER, DEEP):
                simulcast.verify(cell, {"simulcast": sfu(sending)})
            for cell in (CLEAN, RECEIVER):
                with self.assertRaisesRegex(ValueError, "unimpaired"):
                    simulcast.verify(cell, {"simulcast": sfu(sending)})
        with self.assertRaisesRegex(ValueError, "no simulcast RID"):
            simulcast.verify(SENDER, {"simulcast": sfu(0)})

    def test_cpu_limitation_by_layer(self):
        observed = sfu(2)
        for layer, cpu in zip(observed["layers"], (1, 2, 90)):
            layer["quality_limitation_durations"].update(bandwidth=99 - cpu, cpu=cpu, none=1)
        observed["layers"].reverse()
        self.assertEqual(simulcast.verify(SENDER, {"simulcast": observed}), 2)
        # Dormant layers still need valid counters.
        observed["layers"][0]["quality_limitation_durations"]["cpu"] = False
        with self.assertRaisesRegex(ValueError, "limitation"):
            simulcast.verify(SENDER, {"simulcast": observed})
        for i in range(3):
            self.reject(CLEAN, "simulcast", sfu(), "CPU limitation on Clean", "layers", i,
                        "quality_limitation_durations", "cpu", value=0.001)

    def test_unproven_dormancy(self):
        self.reject(SENDER, "simulcast", sfu(1), "without bandwidth", "layers", 0,
                    "quality_limitation_durations", "bandwidth", value=0)
        inverted = sfu()["layers"]
        inverted[0] = {**sfu(0)["layers"][0]}
        self.reject(SENDER, "simulcast", sfu(), "below a transmitting", "layers", value=inverted)

    def test_collapsed_simulcast(self):
        good = sfu()
        for count in (1, 2):
            for key in ("encodings", "sdp_rids", "sfu_rids", "layers"):
                self.reject(SENDER, "simulcast", good, "simulcast", key, value=good[key][:count])
        for rids in (None, ["q", "h", "x"], ["q", "h", "h"]):
            self.reject(SENDER, "simulcast", good, "sfu_rids", "sfu_rids", value=rids)

    def test_software_encoder_on_every_transmitting_layer(self):
        for name in ("h264_NVENC", "VA-API", "unknown", " N/A "):
            # Matching names cannot make a hardware or missing backend valid.
            observed = sfu()
            for layer in observed["layers"]:
                layer["encoder"] = name
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "encoder backend"):
                simulcast.verify(CLEAN, {"simulcast": observed})
        self.reject(CLEAN, "simulcast", sfu(), "hardware encoder", "layers", 2, "encoder", value="VideoToolbox")

    def test_bad_layers(self):
        good = sfu()
        for reason, *path, value in (
            ("inactive", "encodings", 2, "active", False),
            ("inactive", "layers", 2, "active", False),
            ("ordered", "encodings", 0, "scale_resolution_down_by", 1),
            ("SDP", "sdp_video_codecs", ["h264", "vp8"]),
            ("codec", "layers", 0, "codec", "video/vp8"),
            ("codec", "layers", 0, "codec", None),
            ("encoder", "layers", 1, "encoder", "libvpx"),
            ("encoder", "layers", 1, "encoder", None),
            ("counters", "layers", 2, "bytes_sent", 0),
            ("counters", "layers", 2, "frames_sent", 0),
            ("limitation", "layers", 2, "quality_limitation_durations", None),
        ):
            for cell in (CLEAN, SENDER):
                self.reject(cell, "simulcast", good, reason, *path, value=value)
        for height in (None, 360, 540):
            self.reject(CLEAN, "simulcast", good, "heights", "layers", 2, "frame_height", value=height)

    def test_relay_demand(self):
        rungs = ("180p", "360p", "720p")
        for cell in (RELAY_CLEAN, replace(RELAY_CLEAN, mode="receiver"), RELAY, replace(RELAY, mode="sender")):
            for count in range(4):
                for active in combinations(rungs, count):
                    with self.subTest(cell=cell, active=active):
                        evidence = {"ladder": relay(*reversed(active))}
                        if cell == RELAY_CLEAN:
                            evidence["publisher_reports"] = reports()
                        allowed = count > 0 and (cell.scenario != "clean" or "720p" in active)
                        if cell.mode == "sender":
                            allowed &= active in (rungs[:1], rungs[:2], rungs)
                        if allowed:
                            simulcast.verify(cell, evidence)
                        else:
                            with self.assertRaises(ValueError):
                                simulcast.verify(cell, evidence)

    def test_relay_continuous_demand(self):
        manifest = {"ladder": relay("180p", "360p", "720p")}
        with self.assertRaisesRegex(ValueError, "publisher_reports"):
            simulcast.verify(RELAY_CLEAN, manifest)
        timeline = reports()
        with self.assertRaisesRegex(ValueError, "cover"):
            simulcast.verify(RELAY_CLEAN, manifest | {"publisher_reports": timeline[:-1]})
        # A drain report may repeat the final video counters.
        simulcast.verify(RELAY_CLEAN, manifest | {"publisher_reports": [*timeline, timeline[-1]]})
        broken = copy.deepcopy(manifest)
        broken["ladder"]["active_renditions"][0]["frames_sent"] = 1
        with self.assertRaisesRegex(ValueError, "180p invalid frame progress"):
            simulcast.verify(RELAY_CLEAN, broken | {"publisher_reports": timeline})
        for rung in ("180p", "360p"):
            # Native stats omit zero counters. Neither representation proves
            # that the lower rung advanced in the first report.
            for first in ({}, {"frames": 0}):
                with self.subTest(rung=rung, first=first):
                    stalled = reports()
                    stalled[0]["renditions"][rung] = first
                    with self.assertRaisesRegex(ValueError, f"{rung} invalid frame progress in publisher report 1"):
                        simulcast.verify(replace(RELAY_CLEAN, adapter="moq-native-relay"),
                                         manifest | {"publisher_reports": stalled})
            for index in (1, len(timeline) // 2, len(timeline) - 1):
                with self.subTest(rung=rung, index=index):
                    stalled = reports()
                    stalled[index]["renditions"][rung] = stalled[index - 1]["renditions"][rung]
                    with self.assertRaisesRegex(ValueError, f"{rung} invalid frame progress"):
                        simulcast.verify(RELAY_CLEAN, manifest | {"publisher_reports": stalled})

    def test_relay_ladder(self):
        for active, reason in ((("180p",), "inactive on clean"), ((), "no transmitted")):
            with self.assertRaisesRegex(ValueError, reason):
                simulcast.verify(RELAY_CLEAN, {"ladder": relay(*active)})
        good = relay("180p")
        for reason, *path, value in (
            ("3 renditions", "catalog_renditions", good["catalog_renditions"][1:]),
            ("3 renditions", "catalog_renditions", good["catalog_renditions"][::-1]),
            ("3 renditions", "catalog_renditions", 2, "height", 540),
            ("codecs", "catalog_renditions", 2, "codec", "vp09.00.10.08"),
            ("not in the catalog", "active_renditions", 0, "name", "1080p"),
            ("no transmitted", "active_renditions", []),
            ("counters", "active_renditions", 0, "bytes_sent", 0),
        ):
            self.reject(RELAY, "ladder", good, reason, *path, value=value)

    def test_required_by_topology(self):
        for cell, key in ((CLEAN, "simulcast"), (RELAY, "ladder")):
            with self.assertRaisesRegex(ValueError, f"missing {key}"):
                simulcast.verify(cell, {})
        with self.assertRaisesRegex(ValueError, "quality_limitation_durations"):
            simulcast.verify(Cell("webrtc-chrome-p2p", "bufferbloat", "clean", "sender"), {})


if __name__ == "__main__":
    unittest.main()
