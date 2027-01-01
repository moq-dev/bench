"""A run reaches its suite's latest only when every cell passed, and is never overwritten."""

import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from grader import perceptual
from grader.voice import registry
from grader.voice.normalize import word_errors
from grader.voice.recovery import graded_outages
from runner import __main__ as av_runner, bundle, host as monitor, transport
from runner.matrix import GROUPS, POLICY, ROWS, Cell, Row
from runner.voice import bundle as voice_bundle, matrix, run as voice_runner
from runner.voice.matrix import VOICE_ROWS, voice_profiles
from . import __main__ as main
from . import diff, report, run, synthetic, synthetic_voice, voice
from .__main__ import SUITES, gap, lay_out, preview, publish, pull
from .store import Bucket

RUN, COMMIT = "2020-01-01T0000Z-abcdef0", "abcdef0" + "0" * 33
NEXT, NEXT_COMMIT = "2020-02-01T0000Z-abcdef1", "abcdef1" + "0" * 33
HOST = dict(cpu="Test CPU", arch="x86_64", cores=8, kernel="7.0.0")
LATEST = sorted(suite.LATEST for suite in SUITES.values())


class S3(BaseHTTPRequestHandler):
    """The four S3 calls the store makes, with the conditional writes R2 documents."""

    protocol_version = "HTTP/1.1"
    # Send each reply in one segment, or every request waits 40 ms for a delayed ACK.
    wbufsize = -1
    disable_nagle_algorithm = True

    def handle_expect_100(self):
        # boto3 holds the body back until this arrives.
        super().handle_expect_100()
        self.wfile.flush()
        return True

    def reply(self, status, body=b"", **headers):
        self.send_response(status)
        for name, value in {"Content-Length": len(body), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        with self.server.lock:
            held = self.server.objects.get(self.path)
            self.server.log.append(self.path)
            if self.server.outage and self.path.endswith(self.server.outage):
                return self.reply(403, b"<Error><Code>AccessDenied</Code></Error>")
            if self.headers["Content-MD5"] != base64.b64encode(hashlib.md5(body).digest()).decode():
                return self.reply(400)
            none, match = self.headers["If-None-Match"], self.headers["If-Match"]
            # Only a conditional write can prove that nothing was overwritten.
            if not none and not match:
                return self.reply(400, b"<Error><Code>Unconditional</Code></Error>")
            if self.server.locked and held is not None and self.path.startswith("/test/runs/"):
                return self.reply(409, b"<Error><Code>ObjectLockedByBucketPolicy</Code></Error>")
            if (none == "*" and held is not None) or (match and (held is None or match != tag(held))):
                return self.reply(412, b"<Error><Code>PreconditionFailed</Code></Error>")
            self.server.objects[self.path] = body
        self.reply(200, ETag=tag(body))

    def do_GET(self):
        body = self.server.objects.get(self.path)
        if body is None:
            return self.reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
        self.reply(200, body, ETag=tag(body))

    do_HEAD = do_GET

    def log_message(self, *_):
        pass


def tag(body):
    return f'"{hashlib.md5(body).hexdigest()}"'


MADE_UP = {suite.SUITE: made_up for suite, made_up in ((run, synthetic), (voice, synthetic_voice))}


def setUpModule():
    # Building, checking and uploading bundles holds the GIL, so run independent cases in a few processes.
    global POOL
    POOL = unittest.enterModuleContext(ProcessPoolExecutor(min(4, os.cpu_count() or 1)))


@contextlib.contextmanager
def storage():
    """Serve an empty store. Yield the server and a client for it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), S3)
    server.objects, server.log, server.lock, server.outage, server.locked = {}, [], threading.Lock(), None, False
    # The default poll makes every shutdown wait half a second.
    thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01))
    thread.start()
    try:
        with patch.dict(os.environ, R2_ACCESS_KEY_ID="id", R2_SECRET_ACCESS_KEY="secret"):
            bucket = Bucket(f"http://127.0.0.1:{server.server_port}", "test")
        yield server, bucket
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def interrupted(case, root, outage):
    """Publish while one file is refused, then again. Return whether each step went as it should."""
    with contextlib.ExitStack() as stack:
        for module, name in case.modules:
            stack.enter_context(patch.object(module, name, return_value=case.cells))
        server, bucket = stack.enter_context(storage())
        server.locked, server.outage = True, outage
        latest, refused = f"/test/{case.suite.LATEST}", False
        try:
            publish(case.suite, root, bucket, RUN, COMMIT, HOST)
        except Exception:
            refused = True
        early = latest in server.objects
        # The same bundle finishes the job.
        server.outage = None
        publish(case.suite, root, bucket, RUN, COMMIT, HOST)
        return refused, early, json.loads(server.objects[latest])["runs"][0]["run_id"]


def build(name, root, marked):
    """Make up a suite's full bundle and check it."""
    MADE_UP[name].bundle(root, marked=marked)
    return SUITES[name].check(root)


def refusals(name, root):
    """Build an unmarked bundle, then hide one seed of each row's first cell. Return what the check found and said."""
    suite = SUITES[name]
    captures, hashes = build(name, root, marked=False)
    cells, said = list(suite.matrix()), {}
    rows = {cell.adapter: cell for cell in reversed(cells)}
    for cell in {cells[0], cells[-1], *rows.values()}:
        path = root / cell.path / str(suite.SEEDS[-1])
        path.rename(root / "aside")
        try:
            suite.check(root)
            said[cell] = "accepted"
        except ValueError as error:
            said[cell] = str(error)
        (root / "aside").rename(path)
    return captures, len(hashes), said


def render(root, dest):
    """Generate the static reports, and return every file."""
    with patch("sys.argv", ["publish", "report", str(root), str(dest)]):
        main.main()
    return {str(file.relative_to(dest)): file.read_bytes() for file in dest.rglob("*") if file.is_file()}


class FullMatrix(unittest.TestCase):
    """The real matrices, checked without uploading."""

    def test_every_cell_is_required(self):
        with tempfile.TemporaryDirectory() as temp:
            jobs = {name: POOL.submit(refusals, name, Path(temp) / name) for name in SUITES}
            for (name, suite), files in zip(SUITES.items(), (9, 13), strict=True):
                with self.subTest(suite=name):
                    cells = list(suite.matrix())
                    captures, hashes, said = jobs[name].result()
                    self.assertEqual((list(captures), hashes), (cells, len(cells) * len(suite.SEEDS) * files))
                    self.assertEqual(len(suite.describe(captures, {}, RUN, COMMIT, "published", HOST)["cells"]), len(cells))
                    self.assertEqual({cell.adapter for cell in said}, {cell.adapter for cell in cells})
                    for cell, message in said.items():
                        with self.subTest(cell=cell):
                            self.assertRegex(message, f"{cell.path}/3: missing")


class SyntheticManifests(unittest.TestCase):
    @unittest.skipUnless("tcp-bloat" in POLICY["duration_s"], "Epoch 2 only")
    def test_TcpBloat_synthetic_impairment_has_cross_traffic_receipt(self):
        cell = Cell("webrtc-chrome-p2p", "bufferbloat", "tcp-bloat", "sender")
        observed = synthetic.manifest(cell, marked=True, sizes={"1280x720": 1})
        with tempfile.TemporaryDirectory() as temp:
            report = synthetic.impairment(cell, 1, observed, Path(temp) / "wire_series.jsonl")
        self.assertGreater(report["cross_traffic"]["delivered_bytes"], 0)
        self.assertGreaterEqual(report["cross_traffic"]["peak_backlog_bytes"],
                                report["cross_traffic"]["queue_bytes"] * 0.8)

    @unittest.skipUnless("tcp-bloat" in POLICY["duration_s"], "Epoch 2 only")
    def test_TcpBloat_is_published_as_dynamic(self):
        description = run.scenario("bufferbloat", "tcp-bloat")
        self.assertIn("video.recovery.time_to_720p_ms", description["metrics"])
        self.assertIn("video.recovery.time_to_latency_ms", description["metrics"])

    def test_playback_peer_transport_and_ladder(self):
        row = Row("hls-tcp", "playback-relay", ("moq",), ("moq",), "runner",
                  peer_transport="websocket-tcp", supported_scenarios=("clean",))
        cell = Cell("playback-test", "bufferbloat", "clean", "receiver")
        with patch.dict(ROWS, {cell.adapter: row}):
            manifest = synthetic.manifest(cell, marked=True, sizes=synthetic.SIZES)
            self.assertEqual(manifest["peer"]["transport"], "websocket-tcp")
            transport.verify_peer(cell, manifest)
            self.assertEqual(tuple(tuple(rung[field] for field in ("width", "height"))
                                 for rung in manifest["ladder"]["catalog_renditions"]), synthetic.SIZES)
            self.assertEqual(len(manifest["peer"]["ladder"]["active_renditions"]), len(synthetic.SIZES))


def retained_voice(epoch: int) -> dict:
    """Read a retained run.json. Only the published one is large enough to compress."""
    path = Path(__file__).parent / f"fixtures/voice-epoch-{epoch}.json"
    return json.loads(path.read_bytes() if path.exists() else gzip.decompress(path.with_suffix(".json.gz").read_bytes()))


class Reports(unittest.TestCase):
    def test_voice_report_handles_partial_reply_and_spaces_caller_columns(self):
        data = retained_voice(3)
        del data["groups"]["reply"]
        files = dict(report.charts(data, Path(".")))
        self.assertNotIn("tts-blackout-2000", files)
        chart = ET.fromstring(files["budget-1500-1500"])
        width = float(chart.get("viewBox").split()[2])
        rows = defaultdict(list)
        for node in chart.iter("{http://www.w3.org/2000/svg}text"):
            if float(node.get("y")) >= 469:
                # Generous average advances: semibold labels at 14px and regular values at 13px.
                size = len(node.text) * (8 if node.get("class") == "label" else 6.5)
                left = float(node.get("x")) - {None: 0, "start": 0, "middle": size / 2, "end": size}[node.get("text-anchor")]
                rows[node.get("y")].append((left, left + size, node.text))
        self.assertEqual(len(rows["469"]), 8)
        for spans in rows.values():
            spans.sort()
            self.assertGreaterEqual(spans[0][0], 0)
            self.assertLessEqual(spans[-1][1], width)
            for before, after in zip(spans, spans[1:]):
                self.assertLess(before[1], after[0], (before, after))

    def test_real_pairs_and_ties(self):
        # The independent medians (5, 5) do not describe any seed.
        self.assertEqual(report.medoid({"1": (0, 5), "2": (5, 4), "3": (10, 14)}), "2")
        self.assertEqual(report.medoid({"3": (1, 2), "2": (1, 4)}), "2")

    def test_slow_updates_stay_visible_across_freezes(self):
        scenario, adapter = "bufferbloat/cellular-deep", "moq-native-direct"
        path = f"{adapter}/{scenario}/sender"
        seeds = {str(i): dict(metrics={report.DELAY: delay}) for i, delay in enumerate([300, 100, 200], 1)}
        data = dict(kind="preview", run_id=RUN, warmup_s=0, scenarios={scenario: run.scenario(*scenario.split("/"))},
                    cells={path: dict(status="ok", seeds=seeds)})
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / path / "3/timeline.jsonl"
            file.parent.mkdir(parents=True)
            rows = [dict(capture_ms=200 + i * 100, latency_ms=200, phase="steady", fresh=True, height=360) for i in range(5)]
            file.write_text("\n".join(map(json.dumps, rows)))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender", {adapter: [path]}, link))
            self.assertEqual(len({dot.attrib["cx"] for dot in chart.findall(".//{*}circle")}), 5)
            self.assertIn("seed 3", "".join(chart.itertext()))

    def test_delay_strip_breaks_at_the_freeze_boundary(self):
        scenario, adapter = "bufferbloat/cellular-deep", "moq-native-direct"
        path = f"{adapter}/{scenario}/sender"
        data = dict(kind="preview", run_id=RUN, warmup_s=0, scenarios={scenario: run.scenario(*scenario.split("/"))},
                    cells={path: dict(status="ok", seeds={"1": dict(metrics={report.DELAY: 120})})})
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / path / "1/timeline.jsonl"
            file.parent.mkdir(parents=True)
            file.write_text("\n".join(json.dumps(dict(capture_ms=at, latency_ms=120, phase="steady", fresh=True, height=720))
                                        for at in (100, 150)))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender", {adapter: [path]}, link))
            self.assertEqual(len(chart.findall(".//{*}circle[@class='delay dot']")), 2)

    def test_twenty_fps_cadence_is_not_frozen(self):
        scenario, adapter = "bufferbloat/cellular-deep", "moq-native-direct"
        path = f"{adapter}/{scenario}/sender"
        data = dict(kind="preview", run_id=RUN, warmup_s=0, scenarios={scenario: run.scenario(*scenario.split("/"))},
                    cells={path: dict(status="ok", seeds={"1": dict(metrics={report.DELAY: 120})})})
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / path / "1/timeline.jsonl"
            file.parent.mkdir(parents=True)
            file.write_text("\n".join(json.dumps(dict(capture_ms=at, latency_ms=120, phase="steady", fresh=True, height=720))
                                        for at in range(100, 30_100, 50)))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender", {adapter: [path]}, link))
            self.assertEqual(chart.findall(".//{*}path[@class='freeze']"), [])

    def test_freeze_crossing_warmup_keeps_the_actual_gap(self):
        scenario, adapter = "bufferbloat/cellular-deep", "moq-native-direct"
        path = f"{adapter}/{scenario}/sender"
        data = dict(kind="preview", run_id=RUN, warmup_s=1, scenarios={scenario: run.scenario(*scenario.split("/"))},
                    cells={path: dict(status="ok", seeds={"1": dict(metrics={report.DELAY: 0})})})
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / path / "1/timeline.jsonl"
            file.parent.mkdir(parents=True)
            # A 200 ms gap across the boundary leaves 100 ms frozen after warmup.
            count = (data["warmup_s"] + data["scenarios"][scenario]["duration_s"]) * 30
            file.write_text("\n".join(json.dumps(dict(capture_ms=i * 1000 / 30, latency_ms=0,
                                                    phase="warmup" if i < 30 else "steady", fresh=True, height=720))
                                        for i in (27, *range(33, count))))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender", {adapter: [path]}, link))
            freezes = chart.findall(".//{*}path[@class='freeze']")
            self.assertEqual([marker.attrib["d"] for marker in freezes], ["M226.00 298H228.86"])

    def test_on_grid_frames_stay_in_one_delay_segment(self):
        scenario, adapter = "bufferbloat/cellular-deep", "moq-native-direct"
        path = f"{adapter}/{scenario}/sender"
        data = dict(kind="preview", run_id=RUN, warmup_s=0, scenarios={scenario: run.scenario(*scenario.split("/"))},
                    cells={path: dict(status="ok", seeds={"1": dict(metrics={report.DELAY: 120})})})
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / path / "1/timeline.jsonl"
            file.parent.mkdir(parents=True)
            file.write_text("\n".join(json.dumps(dict(capture_ms=at, latency_ms=120, phase="steady", fresh=True, height=720))
                                        for at in (1000, 1033, 1066)))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender", {adapter: [path]}, link))
            self.assertEqual(len(chart.findall(".//{*}path[@class='delay']")), 1)

    def test_choppy_stacks_have_separate_shared_scale_strips(self):
        scenario = "bufferbloat/cellular-deep"
        adapters = ("stack-a", "stack-b")
        paths = {adapter: f"{adapter}/{scenario}/sender" for adapter in adapters}
        cells = {
            path: dict(status="ok", seeds={"1": dict(metrics={report.DELAY: delay})})
            for path, delay in zip(paths.values(), (120, 480))
        }
        data = dict(kind="preview", run_id=RUN, warmup_s=0,
                    scenarios={scenario: run.scenario(*scenario.split("/"))}, cells=cells)
        with tempfile.TemporaryDirectory() as temp:
            for adapter, path in paths.items():
                target = Path(temp) / path / "1"
                target.mkdir(parents=True)
                if adapter == "stack-a":
                    rows = [(100, 120, 720), (200, 125, 720), (300, 130, 720), (900, 140, 360)]
                else:
                    rows = [(100, 450, 360), (700, 460, 360), (1700, 470, 720), (2800, 480, 720)]
                target.joinpath("timeline.jsonl").write_text("\n".join(json.dumps(dict(
                    capture_ms=at, latency_ms=latency, phase="steady", fresh=True, height=height
                )) for at, latency, height in rows))
            link = data["scenarios"][scenario]["links"]["sender"]["up"]
            chart = ET.fromstring(report.timeline(data, Path(temp), scenario, "sender",
                                                  {adapter: [path] for adapter, path in paths.items()}, link))
            strips = chart.findall(".//{*}g[@class='delay-strip']")
            self.assertEqual([strip.attrib["data-stack"] for strip in strips], list(adapters))
            self.assertEqual({strip.attrib["data-y-max"] for strip in strips}, {"480"})
            self.assertEqual(len(chart.findall(".//{*}text[.='0 s']")), 1)
            self.assertEqual(len(chart.findall(".//{*}text[.='30 s']")), 1)
            delays = chart.findall(".//{*}circle[@class='delay dot']") + chart.findall(".//{*}path[@class='delay']")
            self.assertGreaterEqual(len(delays), 4)
            self.assertNotEqual({element.attrib["cy"] for element in strips[0].iter() if element.attrib.get("class") == "delay dot"},
                                {element.attrib["cy"] for element in strips[1].iter() if element.attrib.get("class") == "delay dot"})
            self.assertNotIn("stroke-dasharray", ET.tostring(chart).decode())

    def test_retained_voice_epochs(self):
        """Runs from before run.json carried its own columns: epoch 1 as published, and trimmed, made-up ones for 2 and 3."""
        now = ["End of turn ms", "WER %", "Speech arrived ms", "Lost at end ms", "Speech heard %", "Caller silent %", "Codec kb/s",
               "TTFA ms", "Reply heard %", "Silence %", "Reply audio %", "Reply ViSQOL"]
        before = [label for label in now if label != "Speech arrived ms"]
        for epoch, columns in ((1, before), (3, now)):
            with self.subTest(epoch=epoch), tempfile.TemporaryDirectory() as temp:
                data = retained_voice(epoch)
                self.assertNotIn("columns", data)
                root, prefix = Path(temp), f"runs/voice-epoch-{epoch}/{data['run_id']}"
                entry = {key: data[key] for key in ("run_id", "epoch", "schema_version")} | dict(run=f"{prefix}/run.json")
                main.write(root / prefix / "run.json", data)
                main.write(root / voice.LATEST, dict(kind=data["kind"], runs=[entry]))
                report.generate(root, root / "out", [voice])
                files = {file.name: file.read_text() for file in (root / "out").rglob("*") if file.is_file()}
                header = next(line for line in files["results.md"].splitlines() if line.startswith("| Stack"))
                self.assertEqual(header, f"| Stack | Scenario / mode | {' | '.join(columns)} | Evidence |")
                chart = ET.fromstring(files["budget-1500-1500.svg"])
                heads = [text.text for text in chart.iter("{http://www.w3.org/2000/svg}text") if text.get("y") == "469"]
                self.assertEqual(heads, ["Stack / seed range", *columns[:columns.index("TTFA ms")]])
                self.assertIn("tts-blackout-2000.svg", files)
                # Epoch 1 swept every max latency under other names, and each still has its row.
                limits = {data["scenarios"][name]["budget_ms"] for name in data["scenarios"] if data["scenarios"][name].get("start_ms") == 1500}
                for limit in limits:
                    self.assertIn(f"moq-js-direct · {limit} ms", files["budget-1500-1500.svg"])
                for bad in (dict(epoch=9), dict(schema_version=18)):
                    main.write(root / voice.LATEST, dict(kind=data["kind"], runs=[entry | bad]))
                    with self.assertRaisesRegex(ValueError, "unknown epoch"):
                        report.generate(root, root / "out", [voice])

    def test_epoch_4_reports_what_a_dropout_adds_at_each_place(self):
        script = """if True:
            import json, sys
            from pathlib import Path
            from unittest.mock import patch
            from publish import report, synthetic_voice, voice
            from runner.voice import bundle
            cells = [cell for cell in voice.matrix() if cell.adapter in ("ws-opus", "webrtc-pion-p2p") and (cell.profile == "clean" or cell.profile.startswith("tts-"))]
            root = Path(sys.argv[1])
            with patch.object(bundle, "voice_matrix", lambda: cells), patch.object(voice, "matrix", lambda: cells), patch.object(synthetic_voice, "matrix", lambda: cells):
                synthetic_voice.bundle(root, marked=False)
                data = voice.describe(voice.check(root)[0], {}, "2020-01-01T0000Z-abcdef0", "abcdef0", "published", dict(cpu="", arch="", cores=1, kernel=""))
            print(json.dumps(dict(data=data, files={name: body.decode() for name, body in report.build_report(data, root, "runs/x").items()})))"""
        with tempfile.TemporaryDirectory() as temp:
            made = subprocess.run([sys.executable, "-c", script, temp], cwd=registry.ROOT, env={**os.environ, registry.VARIABLE: "4"},
                                  text=True, capture_output=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        data, files = json.loads(made.stdout).values()
        self.assertEqual(data["groups"]["reply"]["scenarios"], [f"tts-blackout-{at}" for at in ("500-start", "500-mid", "1500-start", "1500-mid")])
        self.assertEqual(len({scenario["label"] for scenario in data["scenarios"].values()}), 32)
        for path, cell in data["cells"].items():
            added = [seed["metrics"]["downlink.added_delay_ms"] for seed in cell["seeds"].values()]
            self.assertEqual(any(added), "/clean/" not in path, path)
        self.assertEqual([name for name in files if "tts-" in name], ["charts/tts-blackout-1500-start.svg", "charts/tts-blackout-1500-mid.svg"])
        for place, axes, others in (("start", ["TTFA ms", "Reply heard %"], ["Reply added ms", "Silence %", "Reply audio %", "Reply gaps"]),
                                    ("mid", ["Reply added ms", "Reply heard %"], ["Reply audio %", "Reply gaps"])):
            with self.subTest(place=place):
                chart = files[f"charts/tts-blackout-1500-{place}.svg"]
                found = [re.search(rf'<text x="{x}" y="{y}"[^>]*>([^<]*)<', chart)[1] for x, y in ((498, 433), (86, 98))]
                heads = [text.text for text in ET.fromstring(chart).iter("{http://www.w3.org/2000/svg}text") if text.get("y") == "469"]
                self.assertEqual((found, heads), (axes, ["Stack / seed range", *axes, *others]))
                self.assertIn(f"{place}-of-reply" if place == "start" else "mid-reply", chart)
        header = next(line for line in files["results.md"].splitlines() if line.startswith("| Stack"))
        self.assertIn("| TTFA ms | Reply heard % | Reply added ms | Silence % | Reply audio % | Reply gaps | Reply ViSQOL |", header)

    def test_only_a_selected_rehearsal_reports_a_staged_epoch(self):
        staged = registry.STAGED or registry.ACTIVE
        data = retained_voice(3) | dict(epoch=staged, schema_version=registry.EPOCHS[staged].schema_version)
        with tempfile.TemporaryDirectory() as temp, patch.object(registry, "STAGED", staged):
            root = Path(temp)
            name = f"{voice.folder(staged)}/{data['run_id']}/run.json"
            for kind, selected, shown in (("preview", registry.EPOCHS[1], False), ("preview", registry.EPOCHS[staged], True),
                                          ("published", registry.EPOCHS[staged], False)):
                with self.subTest(kind=kind, selected=selected.number), patch.object(registry, "SELECTED", selected):
                    main.write(root / name, data | dict(kind=kind))
                    entry = {key: data[key] for key in ("run_id", "epoch", "schema_version")} | dict(run=name)
                    main.write(root / voice.LATEST, dict(kind=kind, runs=[entry]))
                    with contextlib.nullcontext() if shown else self.assertRaisesRegex(ValueError, "is staged"):
                        report.generate(root, root / "out", [voice])

    def test_publish_takes_the_epoch_on_either_side_of_its_command(self):
        number = str(registry.STAGED or registry.ACTIVE)
        for place in (["--epoch", number, "check"], ["check", "--epoch", number]):
            with self.subTest(place=place):
                found = subprocess.run([sys.executable, "-m", "publish", *place, "--help"], cwd=registry.ROOT, capture_output=True, text=True)
                self.assertEqual(found.returncode, 0, found.stderr)
                self.assertIn(f"(default: {number})", found.stdout)

    def test_a_metric_added_to_the_registry_reaches_every_consumer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("grader", "runner", "publish", "profiles"):
                shutil.copytree(registry.ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(registry.ROOT / "flake.lock", root)
            with (root / "profiles/voice/schema.toml").open("a") as file:
                file.write("""
[metrics."uplink.made_up_ms"]
label = "Made up delay"
about = "Only in this test."
table = "caller"
unit = "ms"
better = "lower"
kinds = ["clean"]
with = ["uplink.wer"]
type = "number"
min = 5
max = 9
required = true
since_schema = 20
column = { label = "Made up ms" }
quick = { label = "made up" }
""")
            script = """if True:
                import json, sys
                from pathlib import Path
                from unittest.mock import patch
                from grader.voice.report import validate
                from publish import report, synthetic_voice, voice
                from runner import quick
                from runner.voice import bundle
                cells = [cell for cell in voice.matrix() if cell.adapter == "ws-opus" and cell.profile in ("clean", "blackout-500-mid")]
                root = Path(sys.argv[1])
                with patch.object(bundle, "voice_matrix", lambda: cells), patch.object(voice, "matrix", lambda: cells), patch.object(synthetic_voice, "matrix", lambda: cells):
                    synthetic_voice.bundle(root, marked=False)
                    data = voice.describe(voice.check(root)[0], {}, "2020-01-01T0000Z-abcdef0", "abcdef0", "published", dict(cpu="", arch="", cores=1, kernel=""))
                refused = []
                for value in (None, 4, 10):
                    graded = json.loads((root / "ws-opus/clean/sender/1/report.json").read_text())
                    graded["uplink"].pop("made_up_ms") if value is None else graded["uplink"].update(made_up_ms=value)
                    try:
                        validate(graded)
                    except ValueError as error:
                        refused.append(str(error))
                files = report.build_report(data, root, "runs/x")
                print(json.dumps(dict(data=data, refused=refused, quick=quick.VOICE_METRICS, results=files["results.md"].decode())))"""
            environment = os.environ | dict(PYTHONPATH=str(root))
            done = subprocess.run([sys.executable, "-c", script, str(root / "bundle")], cwd=root, env=environment, text=True, capture_output=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            found, key = json.loads(done.stdout), "uplink.made_up_ms"
        data = found["data"]
        self.assertEqual(found["refused"], [f"missing voice metric {key}", *[f"invalid voice metric {key}"] * 2])
        self.assertEqual(data["metrics"][key], dict(label="Made up delay", unit="ms", better="lower", about="Only in this test.", **{"with": ["uplink.wer"]}))
        self.assertEqual([table["label"] for table in data["tables"] if key in table["keys"]], ["Caller to agent"])
        self.assertEqual([key in data["scenarios"][name]["metrics"] for name in ("clean", "blackout-500-mid")], [True, False])
        self.assertTrue(5 <= data["cells"]["ws-opus/clean/sender"]["summary"][key]["median"] <= 9)
        self.assertEqual(data["columns"][-1], dict(key=key, label="Made up ms"))
        self.assertIn("| Reply ViSQOL | Made up ms | Evidence |", found["results"])
        self.assertEqual(found["quick"][-1], ["made up", key])

    def test_the_staged_epoch_gates_every_clean_limit(self):
        if registry.STAGED is None:
            self.skipTest("no epoch is staged")
        script = """if True:
            import json, sys
            from pathlib import Path
            from unittest.mock import patch
            from publish import synthetic_voice, voice
            from runner.voice import bundle
            cells = [cell for cell in voice.matrix() if cell.adapter == "moq-js-direct" and cell.profile in ("clean", "clean-max-100", "clean-max-5000")]
            root = Path(sys.argv[1])
            with patch.object(bundle, "voice_matrix", lambda: cells), patch.object(voice, "matrix", lambda: cells), patch.object(synthetic_voice, "matrix", lambda: cells):
                synthetic_voice.bundle(root, marked=False)
            refused = {}
            for cell in cells:
                voice.capture(root, cell, 1)
                path = root / cell.path / "1/report.json"
                report = json.loads(path.read_text())
                report["uplink"]["speech_coverage_pct"] = 97
                path.write_text(json.dumps(report))
                try:
                    voice.capture(root, cell, 1)
                except ValueError as error:
                    refused[cell.profile] = str(error)
            print(json.dumps(refused))"""
        with tempfile.TemporaryDirectory() as temp:
            done = subprocess.run([sys.executable, "-c", script, str(Path(temp) / "bundle")], cwd=registry.ROOT, text=True, capture_output=True,
                                  env=os.environ | {registry.VARIABLE: str(registry.STAGED)})
        self.assertEqual(done.returncode, 0, done.stderr)
        refused = json.loads(done.stdout)
        self.assertEqual(refused.keys(), {"clean", "clean-max-100", "clean-max-5000"})
        for error in refused.values():
            self.assertIn("insufficient Voice speech coverage", error)

    def test_both_suites(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            built = {name: POOL.submit(build, name, root / "bundles" / name, marked=True) for name in SUITES}
            for name, suite in SUITES.items():
                bundle = root / "bundles" / name
                captures, _ = built[name].result()
                data = suite.describe(captures, {}, RUN, COMMIT, "synthetic", HOST)
                if suite is voice:
                    cell = data["cells"]["ws-opus/blackout-500-mid/sender"]
                    for key in ("uplink.end_of_turn_ms", "uplink.speech_arrived_ms"):
                        cell["seeds"]["1"]["metrics"][key] = None
                        cell["summary"][key] = None
                lay_out(suite, root, data, {cell: bundle / cell.path for cell in captures})

            files, again = POOL.map(render, (root, root), (root / "first", root / "again"))
            self.assertEqual(files, again)
            for suite, media in [(run, "comparison.mp4"), (voice, "conversation.wav")]:
                alias = Path(suite.LATEST).stem
                base = f"https://bench.moq.dev/{suite.FOLDER}/{RUN}"
                body = files[f"{alias}/summary.json"]
                self.assertLess(len(body), 20_000)
                summary = json.loads(body)
                self.assertEqual(summary["kind"], "synthetic")
                self.assertEqual(summary["host"], HOST)
                self.assertEqual(summary["results"], f"{base}/results.md")
                self.assertEqual(set(summary["charts"]), {f"{base}/{k.split('/', 1)[1]}" for k in files if k.startswith(f"{alias}/charts/")})
                table = files[f"{alias}/results.md"].decode()
                description = json.loads((root / suite.FOLDER / RUN / "run.json").read_text())
                self.assertEqual(summary["notes"], description["notes"])
                for note in description["notes"]:
                    self.assertIn(note["about"], table)
                self.assertIn("Test CPU", table)
                self.assertIn("0.0.0", table)
                self.assertIn("ViSQOL", table)
                self.assertIn("Silence %", table)
                for cell in suite.matrix():
                    self.assertIn(f"{base}/{cell.path}/2/{media}", table)
                    if "/clean/" in str(cell.path):
                        self.assertIn(str(cell.path), summary["clean"])
            for key, body in files.items():
                if key.endswith(".svg"):
                    self.assertEqual(ET.fromstring(body).tag, "{http://www.w3.org/2000/svg}svg")
                    self.assertIn(b"prefers-color-scheme:dark", body)
                    self.assertNotIn(b"<script", body)
            for scenario in ("cellular-step", "cellular-deep", "av-bloat", "bw-drop"):
                for mode in ("sender", "receiver"):
                    chart = files[f"latest/charts/{scenario}-{mode}-timeline.svg"]
                    for label in (b"capacity", b"720p", b"360p", b'class="freeze"', b"Video delay"):
                        self.assertIn(label, chart)
            quality = files["latest/charts/clean-sender-bitrate-vmaf.svg"]
            for label in [b"Frames received %", b"Frozen %", b"Delivered kb/s", b"Offered kb/s", b"VMAF", b"Video p95 ms", b'class="range"']:
                self.assertIn(label, quality)
            for adapter in ROWS:
                self.assertIn(adapter.encode(), quality)
            sweep = files["voice-latest/charts/budget-500-2500.svg"]
            for label in [*VOICE_ROWS, "100 ms", "1000 ms", "5000 ms", "Codec kb/s", "Speech heard %", "End of turn ms", "Speech arrived ms", "WER %", "Lost at end ms", 'class="outage"']:
                self.assertIn(label.encode(), sweep)
            self.assertNotIn(b"blackout-1500", sweep)
            # Lateness against words. A new column belongs in the table under the plot.
            axes = [re.search(rf'<text x="{x}" y="{y}"[^>]*>([^<]*)<', sweep.decode())[1] for x, y in ((498, 433), (86, 98))]
            self.assertEqual(axes, ["End of turn ms", "WER %"])
            self.assertIn(b"Reply heard %", files["voice-latest/charts/tts-blackout-1500-mid.svg"])


class Cases:
    """What the publisher must do for any suite."""

    @classmethod
    def setUpClass(cls):
        for module, name in cls.modules:
            patcher = patch.object(module, name, return_value=cls.cells)
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.good = Path(temp.name) / "good"
        cls.made_up.bundle(cls.good, marked=False)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root, self.prefix = Path(temp.name), f"{self.suite.FOLDER}/{RUN}"
        self.server, self.bucket = self.enterContext(storage())

    def copy(self):
        root = Path(tempfile.mkdtemp(dir=self.root)) / "bundle"
        shutil.copytree(self.good, root)
        return root

    def rewrite(self, path, change):
        """Replace one JSON file with an edited copy."""
        value = json.loads(path.read_text())
        change(value)
        path.unlink()
        path.write_text(json.dumps(value))

    def reindex(self, root):
        """Let index.json agree with edited evidence, as if the runner had missed the problem."""
        completed = {(cell, seed): self.suite.fingerprint(root / cell.path / str(seed)) for cell in self.cells for seed in self.suite.SEEDS}
        (root / "index.json").unlink()
        (root / "index.json").write_text(json.dumps(self.suite.index(root, completed)))

    def publish(self, root=None, run_id=RUN, commit=COMMIT):
        publish(self.suite, root or self.good, self.bucket, run_id, commit, HOST)

    def held(self, key):
        return json.loads(self.server.objects[f"/test/{key}"])

    def test_audio_measurements_are_paired_and_neutral(self):
        catalog = self.suite.CATALOG["metrics"]
        for section in (("audio",) if self.suite is run else ("uplink", "downlink")):
            for field in perceptual.METRICS:
                metric = catalog[f"{section}.{field}"]
                self.assertNotIn("objective", metric)
                if field in perceptual.DNSMOS:
                    self.assertIn("Microsoft DNSMOS P.835 (CC BY 4.0)", metric["about"])
                    self.assertEqual(metric["with"], [f"{section}.audio_coverage_pct", f"{section}.silence_pct"])
        if self.suite is voice:
            for key in ("aec.aecmos_echo", "aec.aecmos_deg"):
                self.assertNotIn("objective", catalog[key])
                self.assertIn("MIT", catalog[key]["about"])
                self.assertEqual(catalog[key]["kinds"], ["aec"])
                self.assertEqual(catalog[key]["with"], ["aec.speech_coverage_pct", "uplink.silence_pct"])
        for field in ("dnsmos_model_sha256", "aecmos_model_sha256"):
            if self.suite is run and field == "aecmos_model_sha256":
                continue
            cell = self.impaired if field == "dnsmos_model_sha256" else next(c for c in self.cells if c.profile == "aec")
            root = self.copy()
            self.rewrite(root / cell.path / "1/report.json", lambda report: report.update({field: "0" * 64}))
            with self.assertRaisesRegex(ValueError, field):
                self.suite.capture(root, cell, 1)

    def test_publish_twice(self):
        self.publish()
        latest = self.held(self.suite.LATEST)
        self.assertEqual([entry["run_id"] for entry in latest["runs"]], [RUN])
        description = self.held(latest["runs"][0]["run"])
        self.assertEqual((description["epoch"], description["schema_version"], description["kind"]), (self.suite.EPOCH, self.suite.SCHEMA_VERSION, "published"))
        self.assertEqual(Counter(cell["status"] for cell in description["cells"].values()), {"ok": len(self.cells)})
        index = json.loads((self.good / "index.json").read_text())
        self.assertEqual(description["cells"].keys(), index["cells"].keys())
        for path, cell in description["cells"].items():
            self.assertEqual(cell["summary"], cell["summary"] | index["cells"][path])
            served = description["adapters"][path.split("/")[0]]["topology"] in ("sfu", "relay", "playback-relay")
            for metric in ("cpu_per_s", "peak_rss_mb"):
                key = f"resources.server.{metric}"
                self.assertEqual(description["metrics"][key]["better"], "none")
                self.assertEqual(cell["summary"][key] is not None, served)
        # Every listed file is there with its hash, and nothing else is.
        prefix = f"/test/{self.prefix}/"
        listing = self.held(f"{self.prefix}/files.json")
        self.assertEqual({prefix + name for name in listing} | {prefix + "files.json", f"/test/{self.suite.LATEST}"}, self.server.objects.keys())
        self.assertTrue({"summary.json", "results.md"} <= listing.keys())
        for name, entry in listing.items():
            body = self.server.objects[prefix + name]
            self.assertEqual((len(body), hashlib.sha256(body).hexdigest()), (entry["bytes"], entry["sha256"]))

        # A repeat changes nothing. A later run leaves the first one alone.
        before = dict(self.server.objects)
        self.publish()
        self.assertEqual(self.server.objects, before)
        self.publish(None, NEXT, NEXT_COMMIT)
        self.assertEqual([entry["run_id"] for entry in self.held(self.suite.LATEST)["runs"]], [NEXT, RUN])
        self.assertEqual({key: self.server.objects[key] for key in before if key != f"/test/{self.suite.LATEST}"},
                         {key: value for key, value in before.items() if key != f"/test/{self.suite.LATEST}"})
        with self.assertRaisesRegex(ValueError, "not newer"):
            self.publish(None, "2020-01-15T0000Z-abcdef0")

        pull(self.bucket, self.root / "site")
        self.assertEqual(sorted(path.name for path in (self.root / "site").rglob("*.json")), sorted([*LATEST, "run.json", "run.json"]))

    def test_contention_reruns_are_published_and_bounded(self):
        rerun = dict(cell=str(self.impaired.path), seed=1, attempt=1, reason="contended host", timestamp_utc="2026-12-27T18:00:00Z")
        root = self.copy()
        self.rewrite(root / "index.json", lambda value: value.update(contention_reruns=[rerun]))
        self.publish(root)
        description = self.held(self.held(self.suite.LATEST)["runs"][0]["run"])
        self.assertEqual(description["contention_reruns"], [rerun])
        root = self.copy()
        self.rewrite(root / "index.json", lambda value: value.update(contention_reruns=[rerun] * 3))
        with self.assertRaisesRegex(ValueError, "at most 2"):
            self.suite.check(root)

    def test_before_the_first_run_the_site_gets_an_empty_list(self):
        pull(self.bucket, self.root / "site")
        self.assertEqual(sorted(path.name for path in (self.root / "site").rglob("*.json")), LATEST)
        for suite in SUITES.values():
            latest = json.loads((self.root / "site" / suite.LATEST).read_text())
            self.assertEqual((latest["suite"], latest["runs"]), (suite.SUITE, []))
        self.assertEqual(self.server.objects, {})

    def test_the_other_suite_is_left_alone(self):
        """Not even a broken pointer of another suite matters."""
        others = {f"/test/{name}": b"not JSON" for name in LATEST if name != self.suite.LATEST}
        self.server.objects.update(others)
        self.publish()
        self.assertEqual({key: self.server.objects[key] for key in others}, others)
        self.assertFalse(others.keys() & set(self.server.log))

    def test_an_existing_run_is_never_overwritten(self):
        self.publish()
        before = dict(self.server.objects)
        other = self.root / "other"
        self.made_up.bundle(other, salt="other", marked=False)
        for self.server.locked in (False, True):
            with self.subTest(locked=self.server.locked), self.assertRaisesRegex(FileExistsError, "already published"):
                self.publish(other)
            self.assertEqual(self.server.objects, before)

    def test_an_interrupted_upload_is_not_a_run(self):
        outages = ("adapter.json", "summary.json", "index.json", "run.json", self.suite.LATEST)
        jobs = {outage: POOL.submit(interrupted, type(self), self.good, outage) for outage in outages}
        for outage, job in jobs.items():
            with self.subTest(outage=outage):
                refused, early, published = job.result()
                self.assertTrue(refused)
                self.assertFalse(early)
                self.assertEqual(published, RUN)

    def test_check_refuses_what_upload_would(self):
        printed = io.StringIO()

        def command(name, *arguments, commit=COMMIT):
            printed.seek(0)
            printed.truncate()
            with (patch("sys.argv", ["publish", name, "--suite", self.suite.SUITE, *map(str, arguments)]), patch.object(main, "measured", return_value=commit),
                  patch.object(main, "Bucket", return_value=self.bucket), contextlib.redirect_stdout(printed)):
                main.main()
            return printed.getvalue()

        def check(root, commit=COMMIT):
            return command("check", root, commit=commit)

        named = self.root / RUN
        shutil.copytree(self.good, named)
        self.assertEqual(json.loads(check(named)), run.machine())
        with self.assertRaisesRegex(ValueError, "not measured at commit"):
            check(named, NEXT_COMMIT)
        # A fixed publisher may accept the run later, and then needs this.
        self.assertEqual(json.loads(printed.getvalue()), run.machine())
        # The host that uploads may be another one, so it needs the measuring host's own description.
        host = self.root / "host.json"
        for text in ("{}", "[]", json.dumps(HOST | dict(cores="8")), json.dumps(HOST | dict(name="extra")),
                     json.dumps(HOST | dict(cpu="x" * 101)), json.dumps(HOST | dict(cpu="two\nlines"))):
            host.write_text(text)
            with self.subTest(host=text), self.assertRaisesRegex(ValueError, "of the host that measured"):
                command("upload", named, host)
        self.assertEqual(self.server.log, [])
        host.write_text(json.dumps(HOST))
        for target in (host, named, named / "index.json", named / self.impaired.path / "1", named / self.impaired.adapter):
            with self.subTest(link=target):
                saved = target.rename(self.root / "original")
                target.symlink_to(saved)
                with self.assertRaisesRegex(ValueError, "link|unsafe|no index"):
                    command("upload", named, host)
                if target != host:
                    with self.assertRaises(ValueError):
                        check(named)
                target.unlink()
                saved.rename(target)
        for target in (host, named / "index.json", named / self.impaired.path / "1/host.jsonl"):
            with self.subTest(hardlink=target):
                other = self.root / "link"
                other.hardlink_to(target)
                with self.assertRaises(ValueError):
                    command("upload", named, host)
                other.unlink()

        # Alter only shutdown samples, beyond the resource window and without changing the index.
        log = named / self.impaired.path / "1/host.jsonl"
        original = log.read_text()
        last = json.loads(original.splitlines()[-1])
        after = [dict(last, time_ns=last["time_ns"] + i * 10**9, cpu_s=last["cpu_s"] + i) for i in (1, 2)]
        for reason, rows in (("saturation", after), ("clock regressed", [after[0], last]),
                             ("waited", [dict(after[0], max_wait=dict(wait_ms=monitor.MAX_WAIT_MS + 1))])):
            with self.subTest(reason=reason):
                log.write_text(original + "".join(json.dumps(row) + "\n" for row in rows))
                with self.assertRaisesRegex(ValueError, reason):
                    check(named)
                with self.assertRaisesRegex(ValueError, reason):
                    command("upload", named, host)
        log.write_text(original)
        self.assertEqual(self.server.log, [])
        command("upload", named, host)
        self.assertEqual(self.held(f"{self.prefix}/run.json")["host"], HOST)
        self.server.log.clear()
        shutil.rmtree(named)
        self.made_up.bundle(named)
        with self.assertRaisesRegex(ValueError, "synthetic"):
            check(named)
        self.assertEqual(self.server.log, [])

    def test_a_racing_publisher_keeps_its_run(self):
        read = self.bucket.read

        def race(key):
            found = read(key)
            self.server.objects[f"/test/{self.suite.LATEST}"] = b'{"runs":[]}'
            return found

        with patch.object(self.bucket, "read", race), self.assertRaisesRegex(Exception, "PreconditionFailed"):
            self.publish()
        self.assertEqual(self.held(self.suite.LATEST), dict(runs=[]))

    def test_an_incomplete_run_never_updates_latest(self):
        """Bend one cell per case. Each must stop the publisher before it sends a byte."""
        cell = self.impaired.path / "2"
        browser = next(each for each in self.cells if each.adapter in ("webrtc-chrome-p2p", "moq-js-direct")).path / "2"

        def newer(manifest):
            """Move Chromium on in one seed, wherever a role reports it."""
            for pins in (manifest["versions"], manifest.get("peer", {}).get("versions", {})):
                pins.update({name: "1.2.3" for name in pins if name.endswith("chromium")})

        cases = {
            "missing seed": ("missing (Voice )?evidence", lambda root: shutil.rmtree(root / cell)),
            "missing cell": ("missing (Voice )?evidence", lambda root: shutil.rmtree(root / self.impaired.path)),
            "missing file": ("missing (Voice )?evidence", lambda root: (root / cell / "adapter.json").unlink()),
            "missing adapter": ("missing (Voice )?evidence", lambda root: shutil.rmtree(root / self.impaired.adapter)),
            "unfinished matrix": ("no index.json", lambda root: (root / "index.json").unlink()),
            "voided: changed version": ("changed versions", self.edit(browser / "adapter.json", newer)),
            "other schema": ("schema", lambda root: self.rewrite(root / cell / "report.json", lambda value: value.update(schema_version=self.suite.SCHEMA_VERSION - 1))),
            "extra symlink": ("unsafe bundle path", lambda root: (root / "other").symlink_to(root / self.impaired.adapter)),
            "fifo": ("regular file", lambda root: os.mkfifo(root / "pipe")),
            "extra file": ("unexpected files", lambda root: (root / "notes.txt").write_text("hello")),
            "diagnostic receipt": ("unexpected files", lambda root: (root / cell / ".verified.json").write_text("{}")),
            "extra file in a cell": ("unexpected files", lambda root: (root / cell / "video.y4m").write_text("hello")),
            "synthetic data": ("synthetic", lambda root: [self.rewrite(path, lambda value: value.update(synthetic=synthetic.NOTE)) for path in root.rglob("adapter.json")] and self.reindex(root)),
        } | self.voided(cell, self.cells[0].path / "2")
        self.publish()
        for name, (reason, bend) in cases.items():
            with self.subTest(case=name):
                root = self.copy()
                bend(root)
                before, sent = dict(self.server.objects), len(self.server.log)
                with self.assertRaisesRegex(ValueError, reason):
                    self.publish(root, NEXT, NEXT_COMMIT)
                self.assertEqual((self.server.objects, len(self.server.log)), (before, sent))
                shutil.rmtree(root)

    def edit(self, path, change):
        """Change one JSON file, and let the index agree."""
        return lambda root: (self.rewrite(root / path, change), self.reindex(root))

    def reject_seed(self, cell, name, change, reason):
        """The same edited seed must fail upload, grading acceptance and reuse, even with a new receipt."""
        with self.subTest(cell=cell, name=name, reason=reason), tempfile.TemporaryDirectory(dir=self.root) as tmp:
            root = Path(tmp)
            path = root / cell.path / "2"
            shutil.copytree(self.good / cell.path / "2", path)
            file = path / name
            if name.endswith(".jsonl"):
                rows = [json.loads(line) for line in file.read_text().splitlines()]
                change(rows)
                file.write_text("".join(json.dumps(row) + "\n" for row in rows))
            else:
                self.rewrite(file, change)
            with self.assertRaisesRegex(ValueError, reason):
                self.suite.capture(root, cell, 2)
            work = root / "work"
            (work / "evidence").mkdir(parents=True)
            if self.suite is run:
                runner, names = av_runner, bundle.TRANSPORT
            else:
                runner, names = voice_runner, ("profile.toml", "host.jsonl")
                for entry in ("adapter.json", "backend.json", "wire_bytes_series.jsonl", "impairment.report.json", "presentation.json"):
                    (path / entry).rename(work / entry)
            for entry in names:
                (path / entry).rename(work / "evidence" / entry)
            with self.assertRaisesRegex(ValueError, reason) as rejected:
                runner.accept(cell, 2, work, path)
            diagnostic = bundle.Diagnostic(root, False, None, None)
            (path / ".verified.json").write_text(json.dumps(diagnostic.receipt(self.suite.fingerprint(path))))
            jobs = [(cell, 2)]
            self.assertEqual(list(diagnostic.pending(jobs, lambda *args: self.suite.verify_seed(*args, diagnostic=True))), jobs)
            return rejected.exception

    def test_preview_one_diagnostic_seed(self):
        diagnostic = bundle.Diagnostic(self.root / "diagnostic", False, None, None)
        cell = self.impaired
        graded = self.root / "graded"
        shutil.copytree(self.good / cell.path / "1", graded)
        diagnostic.save(graded, cell, 1, self.suite.fingerprint(graded))
        preview(self.suite, self.root / "site", [diagnostic.output], {}, RUN, COMMIT, seeds=[1])
        description = json.loads((self.root / "site" / self.prefix / "run.json").read_text())
        self.assertEqual(description["seeds"], [1])
        self.assertEqual(description["cells"][str(cell.path)]["status"], "ok")

    def test_preview_shows_every_gap(self):
        diagnostic = self.root / "diagnostic"
        ran = [cell for cell in self.cells if cell.adapter == self.impaired.adapter]
        shutil.copytree(self.good / self.impaired.adapter, diagnostic / self.impaired.adapter)
        cell, state = gap(self.suite, f"{ran[-1].path}=void:contended host")
        shutil.rmtree(diagnostic / cell.path / "3")
        preview(self.suite, self.root / "site", [diagnostic], {cell: state}, RUN, COMMIT)
        description = json.loads((self.root / "site" / self.prefix / "run.json").read_text())
        self.assertEqual(description["kind"], "preview")
        self.assertEqual(Counter(value["status"] for value in description["cells"].values()),
                         dict(ok=len(ran) - 1, void=1, missing=len(self.cells) - len(ran)))
        self.assertEqual(description["cells"][str(cell.path)], state)
        self.assertTrue((self.root / "site" / self.prefix / ran[0].path / "1/adapter.json").is_file())
        with self.assertRaises(FileExistsError):
            lay_out(self.suite, self.root / "site", description, {})


class Video(Cases, unittest.TestCase):
    suite, made_up = run, synthetic
    # Every module that asks for the matrix. Uploading all of it per case would take minutes.
    modules = ((bundle, "matrix"), (run, "matrix"), (synthetic, "matrix"))
    # One of each topology on Clean and one impaired profile.
    cells = [cell for cell in run.matrix() if cell.scenario in ("clean", "low-bw")
             and cell.adapter in ("webrtc-chrome-p2p", "webrtc-livekit-sfu", "moq-native-relay")]
    impaired = next(cell for cell in cells if cell.scenario == "low-bw")

    def test_device_and_frame_evidence(self):
        native = self.impaired
        browser = next(cell for cell in self.cells if cell.presentation == "browser" and cell.scenario == "clean")
        self.reject_seed(native, "presentation.json", lambda p: p["applied"].update(phase_ms=0), "delays")
        self.reject_seed(native, "presentation.json", lambda p: p["raw_timestamps"].update(origin_ms=0), "origin_ms")
        self.reject_seed(native, "presentation.json", lambda p: p["raw_timestamps"]["video"].pop(), "frame count")
        self.reject_seed(native, "presentation.json", lambda p: p["raw_timestamps"]["video"][0].update(width=1), "frame does not match")
        self.reject_seed(browser, "presentation.json", lambda p: p["observed"].update(audio_output_ms=0), "receiver.presentation")
        self.reject_seed(browser, "adapter.json", lambda m: m["receiver"]["presentation"].update(decoded_frames=1), "receiver.presentation")
        self.reject_seed(native, "adapter.json", lambda m: m.pop("decoded_sizes"), "decoded_sizes")
        self.reject_seed(native, "adapter.json", lambda m: m.update(decoded_sizes={"1280x720": 2}), "decoded_sizes")
        self.reject_seed(browser, "adapter.json", lambda m: m["decoded_sizes"].clear(), "decoded_sizes")
        self.reject_seed(browser, "report.json", lambda r: r["video"].update(resolution_histogram={"1280x720": 1}), "histogram")
        self.reject_seed(browser, "timeline.jsonl", lambda rows: rows[1].update(capture_ms=rows[0]["capture_ms"]), "capture_ms")
        self.reject_seed(browser, "timeline.jsonl", lambda rows: rows[1].update(phase="steady"), "phase")
        self.reject_seed(browser, "timeline.jsonl", lambda rows: rows[1].update(latency_ms=rows[1]["latency_ms"] + 1), "latency_ms")
        for key, invalid in (("fresh", 1), ("latency_ms", float("inf")), ("lip_sync_ms", "missing")):
            self.reject_seed(browser, "timeline.jsonl", lambda rows: rows[1].pop(key), key)
            self.reject_seed(browser, "timeline.jsonl", lambda rows: rows[1].update({key: invalid}), key)

    def test_peer_and_version_evidence(self):
        p2p = next(cell for cell in self.cells if cell.adapter == "webrtc-chrome-p2p" and cell.scenario == "clean")
        relay = self.impaired
        receiving = next(cell for cell in self.cells if cell.mode == "receiver")
        for cell, keys in ((p2p, ("decoder", "decoded_sizes")), (receiving, ("encoder", "audio_bitrate_bps", "opus_mode"))):
            for key in keys:
                self.reject_seed(cell, "adapter.json", lambda m: m["peer"].pop(key), f"missing peer fields.*{key}")
        self.reject_seed(p2p, "adapter.json", lambda m: m["peer"].update(encoder=m["encoder"]), "cannot report.*encoder")
        for change, reason in ((lambda m: m.pop("peer"), "peer"),
                               (lambda m: m["peer"].update(transport="quic"), "peer.transport"),
                               (lambda m: m["peer"].update(synthetic=synthetic.NOTE), "synthetic"),
                               (lambda m: m["peer"].update(decoder="other"), "peer.decoder"),
                               (lambda m: m["peer"]["versions"].update(extra="1.2.3"), "peer.versions"),
                               (lambda m: m["peer"]["versions"].update(chromium="9.9.9"), "peer.versions"),
                               (lambda m: m["peer"].update(ice_pair=m["ice_pair"]), "different ICE pairs"),
                               (lambda m: m["versions"].update(extra="1.2.3"), "field=versions")):
            self.reject_seed(p2p, "adapter.json", change, reason)
        self.reject_seed(relay, "adapter.json", lambda m: m["peer"]["versions"].pop("moq-relay"), "peer.versions")
        self.reject_seed(relay, "adapter.json", lambda m: m["peer"].update(server_pid=9), "peer.server_pid")

    def test_a_rejected_clean_seed_says_what_it_scored(self):
        clean = next(cell for cell in self.cells if cell.scenario == "clean")
        error = self.reject_seed(clean, "report.json", lambda r: r["audio"].update(audio_coverage_pct=96.5), r"got 96\.5")
        self.assertIn(f"cell={clean.path} seed=2", error.__notes__[0])
        self.assertIn("'audio.audio_coverage_pct': 96.5", error.__notes__[0])

    def test_resume_refuses_synthetic_evidence(self):
        root = self.copy()
        path = root / self.impaired.path / "2"
        av_runner.recheck(path, self.impaired, 2)
        self.rewrite(path / "adapter.json", lambda manifest: manifest.update(synthetic=synthetic.NOTE))
        with self.assertRaisesRegex(ValueError, "field=synthetic"):
            av_runner.recheck(path, self.impaired, 2)

    def test_selected_flow_must_carry_the_clip(self):
        self.reject_seed(self.impaired, "impairment.report.json",
                         lambda report: report["flows"][0].update(up=1, down=1), "media bypassed the selected flow")

    def test_published_moq_route_is_the_verified_hop(self):
        cell = next(cell for cell in self.cells if cell.adapter == "moq-native-relay")
        root = self.copy()
        path = root / cell.path / "1/adapter.json"
        self.rewrite(path, lambda data: data.update(ice_pair=dict(local="127.0.0.1:1", remote="127.0.0.1:2")))
        _, measured = run.capture(root, cell, 1)
        self.assertEqual(measured["hop"], json.loads(path.read_text())["hop"])

    def test_catalog_covers_the_matrix(self):
        self.assertEqual(list(run.CATALOG["metrics"]), sorted(run.KEYS, key=list(run.CATALOG["metrics"]).index))
        self.assertEqual(set(run.CATALOG["metrics"]), set(run.KEYS))
        self.assertEqual(run.CATALOG["adapters"].keys(), ROWS.keys())
        self.assertEqual(run.CATALOG["suites"].keys(), GROUPS.keys())
        self.assertEqual(set(run.CATALOG["scenarios"]), {f"{group}/{name}" for group in GROUPS for name in GROUPS[group]})
        for group, names in GROUPS.items():
            for name in names:
                description = run.scenario(group, name)
                for key in ("label", "about"):
                    self.assertEqual(description[key], run.CATALOG["scenarios"][f"{group}/{name}"][key])
                self.assertTrue(description["label"] and description["about"])
        # Scores that only cover what arrived or trade off latency against freezes must name their pair.
        for key, needs in (("video.vmaf.mean", {"video.frames_received_pct", "video.freeze_pct", "link.bitrate_bps", "link.offered_bitrate_bps"}),
                           ("video.vmaf.p05", {"video.frames_received_pct", "video.freeze_pct", "link.bitrate_bps", "link.offered_bitrate_bps"}),
                           ("video.freeze_pct", {"video.latency_ms.p95", "video.frames_received_pct"}),
                           ("video.latency_ms.p95", {"video.frames_received_pct", "video.freeze_pct"}),
                           ("audio.visqol_mos", {"audio.audio_coverage_pct", "audio.silence_pct"})):
            self.assertLessEqual(needs, set(run.CATALOG["metrics"][key]["with"]))
        for note in run.CATALOG["notes"]:
            self.assertLessEqual(set(note.get("suites", [])), run.CATALOG["suites"].keys())
            self.assertLessEqual(set(note.get("adapters", [])), run.CATALOG["adapters"].keys())
            self.assertLessEqual(set(note.get("metrics", [])), run.CATALOG["metrics"].keys())

    def test_cadence_barcode_and_sync_by_seed(self):
        root = self.copy()
        path = root / self.impaired.path / "2/report.json"

        def update(report):
            report["video"].update(cadence_jitter_ms=33.3, unreadable_frames=7)
            report["av_sync"].update(lip_sync_ms=dict(p05=-80, p50=-20, p95=10, p99=12, abs_p95=80))

        self.rewrite(path, update)
        with self.assertRaisesRegex(ValueError, "unreadable_frames"):
            run.capture(root, self.impaired, 2)
        timeline = path.with_name("timeline.jsonl")
        rows = [json.loads(line) for line in timeline.read_text().splitlines()]
        for row in [row for row in rows if row["phase"] == "steady"][:7]:
            row.update(frame_id=None, latency_ms=None, lip_sync_ms=None, fresh=False)
        timeline.unlink()
        timeline.write_text("".join(json.dumps(row) + "\n" for row in rows))
        _, measured = run.capture(root, self.impaired, 2)
        values = measured["metrics"]
        self.assertEqual(values["video.cadence_jitter_ms"], 33.3)
        self.assertEqual(values["video.unreadable_frames"], 7)
        self.assertEqual(values["av_sync.lip_sync_ms.p05"], -80)
        self.assertEqual(values["av_sync.lip_sync_ms.abs_p95"], 80)
        self.rewrite(path, lambda report: report["video"].update(unreadable_frames=301))
        with self.assertRaisesRegex(ValueError, "unreadable_frames"):
            run.capture(root, self.impaired, 2)

    def test_wire_and_recovery_are_rechecked(self):
        root = self.copy()
        path = root / self.impaired.path / "2"
        wire = path / "wire_series.jsonl"
        rows = wire.read_text().splitlines()
        wire.unlink()
        wire.write_text("\n".join(rows[:-1]))
        with self.assertRaises(ValueError):
            run.capture(root, self.impaired, 2)
        wire.write_text("\n".join(rows))
        self.rewrite(path / "report.json", lambda report: report["video"].update(
            recovery=dict(time_to_720p_ms=None, time_to_latency_ms=None)))
        with self.assertRaisesRegex(ValueError, "recovery"):
            run.capture(root, self.impaired, 2)

    def test_resource_trees_during_scored_seconds(self):
        root = self.copy()
        cell = next(c for c in self.cells if c.adapter == "moq-native-relay" and c.mode == "receiver")
        path = root / cell.path / "1"
        log = path / "host.jsonl"
        start = 5 + POLICY["warmup_s"]
        seconds = POLICY["duration_s"][cell.scenario]

        def process(pid, parent, cpu, mb):
            return dict(ns_pid=pid, pid=100 + pid, ppid=100 + parent, cpu_s=cpu, rss_bytes=mb * 10**6)

        def snapshot(at):
            # The peer sends. Its relay lives under a wrapper and has its own short-lived child.
            extra = [process(7, 4, 2, 11)] if at == 1 else []
            rows = [*extra, process(4, 5, 4 + at / 2, 8), process(5, 3, 3, 5),
                    process(3, 1, 10 + at, 9 if at == 1 else 1), process(2, 1, 1 + at / 4, 6),
                    process(1, 0, 8 * at + 8, 999)]
            return json.dumps(dict(time_ns=(start + at) * 10**9, processes=rows, cpu_s=at + 1, idle_s=at + 1,
                                   steal_s=0, used_bytes=10**9, max_wait=dict(wait_ms=0)))

        log.unlink()
        log.write_text("\n".join(snapshot(at) for at in (-1, 0, 1, seconds, seconds + 1)) + "\n")
        metrics = run.capture(root, cell, 1)[1]["metrics"]
        for role, cores, mb in (("sender", 1, 14), ("receiver", 0.25, 6), ("server", 0.5 + 2 / seconds, 19)):
            self.assertEqual(metrics[f"resources.{role}.cpu_per_s"], cores)
            self.assertEqual(metrics[f"resources.{role}.peak_rss_mb"], mb)
        def server(pid):
            self.rewrite(path / "adapter.json", lambda data: (data.update(server_pid=pid), data["peer"].update(server_pid=pid)))

        server(99)
        with self.assertRaisesRegex(ValueError, "host.jsonl.*roots"):
            run.capture(root, cell, 1)
        server(1)
        with self.assertRaisesRegex(ValueError, "not a child"):
            run.capture(root, cell, 1)

    def test_codec_settings_follow_the_seed(self):
        root = self.copy()
        path = root / self.impaired.path / "2/adapter.json"
        settings = dict(h264_profile="4d401f", audio_bitrate_bps=47000, opus_mode="audio")

        def change(manifest):
            manifest.update(settings)
            manifest["peer"].update({key: value for key, value in settings.items() if key in manifest["peer"]})

        self.rewrite(path, change)
        _, measured = run.capture(root, self.impaired, 2)
        self.assertEqual({key: measured[key] for key in settings}, settings)

    def test_cpu_evidence_per_seed(self):
        self.publish()
        cells = self.held(f"{self.prefix}/run.json")["cells"]
        for cell in self.cells:
            for seed in cells[str(cell.path)]["seeds"].values():
                if ROWS[cell.adapter].transport == "webrtc-udp":
                    self.assertEqual(seed["cpu_limited_pct"], 0 if cell.scenario == "clean" else 1.25)
                else:
                    self.assertIsNone(seed.get("cpu_limited_pct"))

    def test_recheck_sfu_cpu_limit(self):
        root = self.copy()
        cell = next(cell for cell in self.cells if cell.mode == "receiver" and ROWS[cell.adapter].topology == "sfu")
        path = root / cell.path / "2/adapter.json"
        self.rewrite(path, lambda value: value["simulcast"]["layers"][1]["quality_limitation_durations"].update(cpu=1, none=9))
        with self.assertRaisesRegex(ValueError, "cpu_limited_pct"):
            run.capture(root, cell, 2)
        self.rewrite(path, lambda value: value.update(cpu_limited_pct=10))
        with self.assertRaisesRegex(ValueError, "exceeds 2%"):
            run.capture(root, cell, 2)

    def test_bitrate_is_what_the_kernel_counted(self):
        """It comes from the raw counters around the scored seconds, and no derived field can stand in for them."""
        root = self.copy()
        path = root / self.impaired.path / "2/impairment.report.json"
        seconds = POLICY["duration_s"][self.impaired.scenario]

        def count(report):
            readings = [reading[self.impaired.direction] for reading in report["scored"]]
            first, last = (reading["qdiscs"][0] for reading in readings)
            last.update(bytes=first["bytes"] + 124_000 * seconds, backlog=first["backlog"] + 1000 * seconds)
            start, end = (reading["filters"][0]["options"]["actions"][0]["stats"] for reading in readings)
            end.update(bytes=start["bytes"] + 150_000 * seconds)

        self.rewrite(path, count)
        with self.assertRaisesRegex(ValueError, "does not support its verdict"):
            run.capture(root, self.impaired, 2)
        self.rewrite(path, lambda report: report["verdict"].update(scored_bytes=125_000 * seconds, offered_bytes=150_000 * seconds))
        wire = path.parent / "wire_series.jsonl"
        rows = [json.loads(line) for line in wire.read_text().splitlines()]
        report = json.loads(path.read_text())
        begin = round(1000 * POLICY["warmup_s"])
        end = begin + round(1000 * POLICY["duration_s"][self.impaired.scenario])
        for row, reading in zip((row for row in rows if row["time_ms"] in (begin, end)), report["scored"]):
            counters = reading[self.impaired.direction]["qdiscs"][0]
            row[self.impaired.direction].update(bytes=counters["bytes"], backlog=counters["backlog"])
        # `copy()` hard-links the fixture files. Replace this evidence file instead
        # of writing through the link and changing the class-wide baseline.
        wire.unlink()
        wire.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
        _, measured = run.capture(root, self.impaired, 2)
        self.assertEqual(measured["metrics"]["link.bitrate_bps"], 1_000_000)
        self.assertEqual(measured["metrics"]["link.offered_bitrate_bps"], 1_200_000)

    def voided(self, cell, clean):
        """Name what only A/V evidence can get wrong."""
        def bypassed(manifest):
            manifest["encoded_bytes"] = {self.impaired.direction: 1_000_000_000}

        return {
            "voided: media bypassed the link": ("bypassed", self.edit(cell / "adapter.json", bypassed)),
            "voided: wrong media socket": ("stack and kernel disagree", self.edit(cell / "impairment.report.json", lambda value: value["flows"][0].update(local="10.231.0.1:40001"))),
            "voided: fallback transport": ("expected transport", self.edit(cell / "adapter.json", lambda value: value.update(transport="websocket"))),
            "voided: wrong seed": ("wrong impairment", self.edit(cell / "impairment.report.json", lambda value: value.update(seed=1))),
            "voided: wrong presentation": ("wrong plane", self.edit(cell / "presentation.json", lambda value: value.update(plane="decoder"))),
            "voided: no verdict": ("does not support", self.edit(cell / "impairment.report.json", lambda value: value.pop("verdict"))),
            "failed: Clean picture": ("requires video.vmaf", self.edit(clean / "report.json", lambda value: value["video"].update(vmaf=dict(mean=69, p05=60)))),
            "failed: Clean frames": ("frames_received", self.edit(clean / "report.json", lambda value: value["video"].update(frames_received_pct=97))),
            "failed: Clean startup": ("time_to_720p", self.edit(clean / "report.json", lambda value: value["startup"].update(time_to_720p_ms=None))),
            "edited index": ("does not match", lambda root: self.rewrite(root / "index.json", lambda value: value["cells"][str(self.impaired.path)]["video.freeze_pct"].update(median=0))),
        }

    def test_subjective_lip_sync_does_not_fail_clean(self):
        """Lip sync offset is reported neutrally rather than gated on a symmetric Clean threshold."""
        root = self.copy()
        for seed in self.suite.SEEDS:
            self.rewrite(root / self.cells[0].path / str(seed) / "report.json", lambda value: value["av_sync"].update(lip_sync_ms=dict(p05=85, p50=90, p95=95, p99=98, abs_p95=95)))
        self.reindex(root)
        self.publish(root)


class Voice(Cases, unittest.TestCase):
    suite, made_up = voice, synthetic_voice
    modules = ((voice_bundle, "voice_matrix"), (voice, "matrix"), (synthetic_voice, "matrix"))
    # One of each transport on Clean, then on one of them a dropout each way, a cold connect, a new address and echo.
    cells = [cell for cell in voice.matrix() if cell.profile == "clean" and cell.adapter in ("ws-pcm16", "ws-opus", "webrtc-chrome-default", "moq-js-relay")
             or cell.adapter == "moq-js-direct" and cell.profile in ("clean", "aec", "blackout-1500-mid", "cold-connect-200", "nat-rebind", ("tts-blackout-500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-500"))]
    impaired = next(cell for cell in cells if cell.profile == "blackout-1500-mid" and cell.adapter == "moq-js-direct")

    def test_selected_flow_must_carry_the_call(self):
        self.reject_seed(self.impaired, "backend.json",
                         lambda report: report["flows"][0].update(up=1, down=1), "byte floor failed for selected Voice flows")

    def test_device_pacing_wire_and_timeline_evidence(self):
        native = next(cell for cell in self.cells if cell.adapter == "ws-opus")
        self.reject_seed(native, "presentation.json", lambda p: p["downlink"]["applied"].update(audio_output_ms=1), "delays")
        self.reject_seed(self.impaired, "presentation.json", lambda p: p.update(active_ms=[0, 1e20]), "active_ms")
        self.reject_seed(self.impaired, "presentation.json", lambda p: p["downlink"]["observed"].update(audio_output_ms=1), "delays")
        for delta, reason in ((-1, "outran"), (501, "fell behind"), (1e10, "capture window")):
            def shift(manifest):
                times = manifest["agent"]["tts_handoff_ms"]
                times[-1] += delta
            self.reject_seed(self.impaired, "adapter.json", shift, reason)
        self.reject_seed(native, "adapter.json", lambda m: m["agent"]["tts_handoff_ms"].pop(), "whole reply")
        for change, reason in ((lambda rows: rows[1].update(timestamp_ms=0), "timestamp_ms"),
                               (lambda rows: rows[2].update(up_bytes=0), "up_bytes"),
                               (lambda rows: rows[1].update(down_bytes=False), "down_bytes"),
                               (lambda rows: rows.pop(), "veth totals")):
            self.reject_seed(native, "wire_bytes_series.jsonl", change, reason)
        self.reject_seed(native, "voice-timeline.jsonl", lambda rows: rows.pop(), "caller turn")
        self.reject_seed(native, "voice-timeline.jsonl", lambda rows: rows.append(dict(rows[-1], sample_10ms=len(rows))), "caller turn")
        for name in ("voice-timeline.jsonl", "reply-timeline.jsonl"):
            for bad in (dict(epoch=0), dict(schema_version=0), dict(suite="av"), dict(sample_10ms=1), dict(matched=1)):
                self.reject_seed(native, name, lambda rows: rows[0].update(bad), "tick 0")
            self.reject_seed(native, name, lambda rows: rows[0].update(matched=False, latency_ms=None), "coverage")
        self.reject_seed(native, "transcript.json", lambda t: t.update(hypothesis="other"), "word error")
        self.reject_seed(native, "report.json", lambda r: r["downlink"].pop("ttfa_ms"), "missing downlink.ttfa_ms")
        self.reject_seed(native, "report.json", lambda r: r["uplink"].update(unknown=20), "no label for uplink.unknown")
        echo = next(cell for cell in self.cells if cell.profile == "aec")
        self.reject_seed(echo, "voice-timeline.jsonl", lambda rows: rows[-1].update(matched=True, latency_ms=1), "after the caller")
        self.reject_seed(echo, "reply-timeline.jsonl", lambda rows: rows[0].update(latency_ms=1), "latency_ms")

    def test_agent_evidence(self):
        for key, bad in (("negotiated_codec", "aac"), ("sample_rate_hz", 1), ("channels", 2), ("bitrate_bps", 0),
                         ("max_latency_ms", 1500), ("fallback", True), ("renegotiated", True)):
            field = "agent.fallback/renegotiated" if key in ("fallback", "renegotiated") else f"agent.{key}"
            self.reject_seed(self.impaired, "adapter.json", lambda m: m["agent"].update({key: bad}), field)

    def test_a_staged_epoch_is_never_published(self):
        with patch.object(registry, "ACTIVE", registry.SELECTED.number - 1):
            with self.assertRaisesRegex(ValueError, "rehearsal"):
                self.publish()
            self.assertEqual(self.server.objects, {})
            # The A/V suite has epochs of its own, so this gets as far as looking for the bundle.
            with self.assertRaisesRegex(ValueError, "no index.json"):
                main.publish(run, self.root / "missing", None, RUN, COMMIT, HOST)

    def test_active_epoch_records_kernel_address_evidence(self):
        cell = next(c for c in self.cells if c.profile == "nat-rebind")
        _, seed = voice.capture(self.good, cell, 1)
        self.assertTrue({"rebinds", "rebind_ms", "rebind_detected_ms"} <= seed.keys())

    def test_voice_capture_checks_both_roles_before_publication(self):
        root = self.copy()
        for name, field, change in (
                ("moq-js-relay", "versions", lambda v: v["versions"].pop("agent.moq-relay")),
                ("moq-js-direct", "versions", lambda v: v["versions"].pop("caller.moq")),
                ("webrtc-chrome-default", "sdp_features", lambda v: v["agent"].pop("sdp_features")),
                ("ws-opus", "topology", lambda v: v["agent"].update(topology="relay")),
                ("ws-opus", "codec", lambda v: v["agent"].update(codec="pcm16")),
                ("ws-opus", "encoder_backend", lambda v: v.update(encoder_backend="unknown")),
                ("ws-opus", "decoder_backend", lambda v: v["agent"].update(decoder_backend="NVDEC")),
                ("ws-opus", "synthetic", lambda v: v["agent"].update(synthetic=False))):
            cell = next(c for c in self.cells if c.adapter == name and c.profile == "clean")
            path = root / cell.path / "1/adapter.json"
            self.rewrite(path, change)
            with self.subTest(name=name, field=field), self.assertRaisesRegex(ValueError, field):
                voice.capture(root, cell, 1)
            shutil.copyfile(self.good / cell.path / "1/adapter.json", path)

    def test_publish_rejects_missing_or_off_veth_webrtc_signaling(self):
        cell = next(c for c in voice.matrix() if c.adapter == "webrtc-chrome-default" and c.profile == "clean")
        for mutate in (lambda value: value.pop("signaling"),
                       lambda value: value["signaling"][0].update(remote="127.0.0.1:50000")):
            root = self.copy()
            path = root / cell.path / "1/adapter.json"
            self.rewrite(path, mutate)
            self.reindex(root)
            with self.assertRaisesRegex(ValueError, "signaling"):
                voice.check(root)

    def test_voice_capture_requires_kernel_seed_and_reverse_traffic(self):
        cell = self.impaired
        for mutate, message in (
                (lambda value: value["raw"]["up"]["qdisc"]["options"].update(seed=1), "kernel netem seed"),
                (lambda value: value["raw"]["down"]["qdisc"]["options"].pop("seed"), "kernel netem seed"),
                (lambda value: value["veth"].update(down_bytes=0), "both directions")):
            with self.subTest(message=message):
                root = self.copy()
                self.rewrite(root / cell.path / "2/backend.json", mutate)
                with self.assertRaisesRegex(ValueError, message):
                    voice.capture(root, cell, 2)

    def test_resources_only_during_call(self):
        root = self.copy()
        cell = next(c for c in self.cells if c.adapter == "moq-js-relay")
        path = root / cell.path / "1"
        log = path / "host.jsonl"
        before = voice.capture(root, cell, 1)[1]["metrics"]
        self.assertGreater(before["resources.server.cpu_per_s"], 0)
        self.assertGreater(before["resources.agent.peak_rss_mb"], 0)
        self.assertGreater(before["resources.caller.cpu_per_s"], 0)
        samples = [json.loads(line) for line in log.read_text().splitlines()]
        # All roles exist during browser launch and shutdown. Neither is active speech.
        outside = [dict(p, rss_bytes=10**10) for p in samples[0]["processes"]]
        # A walk missing the relay cannot contribute a peak for either endpoint.
        samples.insert(1, dict(samples[0], time_ns=10**9, processes=[p for p in outside if p["ns_pid"] != 4]))
        samples.insert(0, dict(samples[0], time_ns=-10**9, processes=outside))
        samples.append(dict(samples[-1], time_ns=samples[-1]["time_ns"] + 10**9, processes=outside))
        log.unlink()
        log.write_text("".join(json.dumps(sample) + "\n" for sample in samples))
        self.assertEqual(voice.capture(root, cell, 1)[1]["metrics"], before)
        self.rewrite(path / "backend.json", lambda data: data["pids"].update(agent=88))
        self.rewrite(path / "impairment.report.json", lambda data: data["raw"]["pids"].update(agent=88))
        with self.assertRaisesRegex(ValueError, "host.jsonl.*roots"):
            voice.capture(root, cell, 1)

    def test_only_epoch_4_says_when_each_seed_dropped(self):
        for name in voice_profiles():
            scenario = voice.scenario(name)
            seed_fields = {"seed_links", "seed_start_offsets_ms", "seed_after_ttfa_offsets_ms"}
            if scenario["kind"] == "uplink-blackout":
                self.assertTrue({"seed_links", "seed_start_offsets_ms"} <= scenario.keys(), name)
            elif scenario["kind"] == "downlink-blackout":
                self.assertTrue({"seed_links", "seed_after_ttfa_offsets_ms"} <= scenario.keys(), name)
            else:
                self.assertFalse(seed_fields & scenario.keys(), name)
            if scenario["kind"] == "downlink-blackout" and name.endswith("-start"):
                self.assertTrue(scenario["about"].endswith("starting with its first speech."))
        with patch.object(matrix, "POLICY", registry.policy(registry.EPOCHS[4])):
            up, down, first, clean = (voice.scenario(name) for name in ("blackout-500-mid", "tts-blackout-500-mid", "tts-blackout-500-start", "clean"))
        self.assertNotIn("seed_links", clean)
        self.assertEqual((up["seed_start_offsets_ms"], down["seed_after_ttfa_offsets_ms"]), ([0, 150, 350], [-150, 0, 100]))
        self.assertEqual((first["seed_after_ttfa_offsets_ms"], first["placement"]), ([0, 0, 0], "start"))
        self.assertTrue(first["about"].endswith("starting with its first speech."))
        self.assertIn("starts 2.5 to 2.85 s in", up["about"])
        self.assertIn("starting 0.35 to 0.6 s in", down["about"])
        for scenario, starts in ((up, [2.5, 2.65, 2.85]), (down, [0.35, 0.5, 0.6])):
            self.assertEqual(scenario["links"], scenario["seed_links"]["1"])
            for way in ("up", "down"):
                self.assertEqual([scenario["seed_links"][seed][way]["steps"][0]["at_s"] for seed in "123"], starts)

    def test_catalog_covers_the_matrix(self):
        catalog = voice.CATALOG
        self.assertEqual(catalog["adapters"].keys(), VOICE_ROWS.keys())
        self.assertEqual(len(voice.KINDS), len(catalog["groups"]))
        described = {name: voice.scenario(name) for name in voice_profiles()}
        self.assertEqual(len(described), 32 if registry.SELECTED.number >= 4 else 30)
        self.assertNotIn("cellular", catalog["groups"])
        for scenario in described.values():
            if "blackout_ms" in scenario:
                for way, link in scenario["links"].items():
                    self.assertEqual([step["loss_pct"] for step in link["steps"]], [100, 0])
                    self.assertEqual(link["bits_per_second"] is None, way != scenario["direction"])
        grouped = {name: group["scenarios"] for name, group in voice.groups(described).items()}
        self.assertEqual(sorted(sum(grouped.values(), [])), sorted(described))
        # Each caller test comes at every limit, shortest first. Replies and echo have only the default.
        for group, names in grouped.items():
            limits = [described[name]["budget_ms"] for name in names]
            expected = [1000] * len(names) if registry.SELECTED.number >= 4 and group in ("reply", "echo") else ([100, 1000, 5000] * (len(names) // 3) if registry.SELECTED.number >= 4 else ([750] * len(names) if group in ("reply", "echo") else [150, 750, 3000] * (len(names) // 3)))
            self.assertEqual(limits, expected, group)
        self.assertLessEqual(catalog["scenarios"].keys(), described.keys())
        labels = Counter(text["label"] for text in described.values())
        self.assertEqual(set(labels.values()), {1}, labels)
        for note in catalog["notes"]:
            self.assertLessEqual(set(note.get("groups", [])), catalog["groups"].keys())
            self.assertLessEqual(set(note.get("adapters", [])), catalog["adapters"].keys())
            self.assertLessEqual(set(note.get("metrics", [])), catalog["metrics"].keys())
        # Words and lateness are one trade, so neither goes without the other, nor without what was heard.
        for key, needs in (("uplink.wer", {"uplink.end_of_turn_ms", "uplink.trailing_lost_ms", "uplink.speech_coverage_pct"}),
                           ("uplink.entity_accuracy_pct", {"uplink.end_of_turn_ms", "uplink.speech_coverage_pct"}),
                           ("uplink.end_of_turn_ms", {"uplink.speech_arrived_ms", "uplink.wer", "uplink.speech_coverage_pct", "uplink.trailing_lost_ms"}),
                           ("uplink.speech_arrived_ms", {"uplink.end_of_turn_ms", "uplink.wer", "uplink.speech_coverage_pct", "uplink.trailing_lost_ms"}),
                           ("uplink.rebind_wer", {"uplink.end_of_turn_ms", "uplink.speech_coverage_pct"}),
                           ("downlink.latency_ms.p95", {"downlink.audio_coverage_pct"}),
                           ("downlink.visqol_mos", {"downlink.audio_coverage_pct", "downlink.silence_pct"}),
                           ("aec.erle_db", {"aec.speech_coverage_pct", "aec.double_talk_wer"})):
            self.assertLessEqual(needs, set(catalog["metrics"][key]["with"]))
        for key, metric in catalog["metrics"].items():
            self.assertLessEqual(set(metric.get("with", [])), catalog["metrics"].keys())
            # Neither lateness is quoted without the other, whatever it is quoted for.
            delays = {"uplink.end_of_turn_ms", "uplink.speech_arrived_ms"}
            self.assertIn(len(delays & {key, *metric.get("with", [])}), (0, 2), key)

    def test_voice_opus_mode(self):
        for cell in self.cells:
            _, measured = voice.capture(self.good, cell, 1)
            raw = json.loads((self.good / cell.path / "1/adapter.json").read_text())
            self.assertEqual(measured["codec"]["opus_mode"], raw["opus_mode"])

    def voided(self, cell, clean):
        """Name what only Voice evidence can get wrong."""
        edit = self.edit

        def alone(path, change):
            # The runner's index applies the Clean gates too, so it can't agree.
            return lambda root: self.rewrite(root / path, change)

        rebind = next(cell for cell in self.cells if cell.profile == "nat-rebind").path / "2"
        tcp = next(cell for cell in self.cells if cell.adapter == "ws-opus").path / "2/adapter.json"
        reply = next(cell for cell in self.cells if cell.profile == ("tts-blackout-500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-500")).path / "2"
        return {
            "voided: speech bypassed the link": ("byte floor", edit(cell / "adapter.json", lambda value: value["encoded_bytes"].update(up=3_000_000))),
            "voided: wrong protocol": ("wrong media protocol", edit(cell / "backend.json", lambda value: value["flows"][0].update(protocol="tcp"))),
            "voided: wrong TCP connection": ("WebSocket history", edit(tcp, lambda value: value["connections"][0].update(local="10.231.0.1:40001"))),
            "voided: wrong caller TCP port": ("caller.tcp", edit(tcp, lambda value: value["tcp"].update(local="10.231.0.1:40001"))),
            "voided: wrong agent TCP port": ("agent.tcp", edit(tcp, lambda value: value["agent"]["tcp"].update(remote="10.231.0.1:40001"))),
            "voided: decoy socket": ("selected Voice flows", edit(cell / "backend.json", lambda value: value["flows"][0].update(up=1))),
            "voided: no rotation": ("address rotation", edit(rebind / "backend.json", lambda value: value["phase_evidence"][0].update(addresses=["10.231.0.1"]))),
            "voided: fallback transport": ("expected runtime transport", edit(cell / "adapter.json", lambda value: value.update(transport="websocket"))),
            "voided: missing agent": ("field=agent", edit(cell / "adapter.json", lambda value: value.pop("agent"))),
            "voided: fell back": ("fallback", edit(cell / "adapter.json", lambda value: value.update(fallback=True))),
            "voided: other budget": ("max_latency_ms", edit(cell / "adapter.json", lambda value: value.update(max_latency_ms=1500))),
            "voided: wrong seed": ("wrong impairment", edit(cell / "backend.json", lambda value: value.update(seed=1))),
            "voided: step applied late": ("off schedule", edit(cell / "backend.json", lambda value: value["phase_evidence"][0].update(timestamp_ms=9000))),
            "voided: one-way blackout": ("bidirectional", edit(cell / "backend.json", lambda value: value["phase_evidence"][0]["loss_by_direction"].update(down=0))),
            "voided: address never changed": ("rebind", edit(rebind / "backend.json", lambda value: value.update(rebinds=0))),
            "voided: reply already sent": ("unsent", edit(reply / "backend.json", lambda value: value["blackout"].update(end_delivered=dict(bytes=0, packets=0), loss_end_offered=dict(bytes=100, packets=1)))),
            "voided: edited verdict": ("does not support", edit(cell / "impairment.report.json", lambda value: value.update(impaired_bytes=1))),
            "voided: wrong presentation": ("wrong plane", edit(cell / "presentation.json", lambda value: value["downlink"].update(plane="decoder"))),
            "failed: Clean words": ("Clean failed wer", alone(clean / "report.json", lambda value: value["uplink"].update(wer=0.3))),
            "failed: Clean speech": ("speech coverage", alone(clean / "report.json", lambda value: value["uplink"].update(speech_coverage_pct=97))),
            "failed: Clean reply quality": ("visqol", alone(clean / "report.json", lambda value: value["downlink"].update(visqol_mos=4.3))),
            "missing ending": ("trailing_lost_ms", alone(cell / "report.json", lambda value: value["uplink"].pop("trailing_lost_ms"))),
            "missing arrival": ("speech_arrived_ms", alone(cell / "report.json", lambda value: value["uplink"].pop("speech_arrived_ms"))),
            "early ending": ("speech_arrived_ms", alone(cell / "report.json", lambda value: value["uplink"].update(speech_arrived_ms=value["uplink"]["end_of_turn_ms"] + 1))),
            "false ending": ("end_of_turn_ms", alone(cell / "report.json", lambda value: value["uplink"].update(trailing_lost_ms=200, end_of_turn_ms=60))),
            "edited score": ("does not match transcript", edit(cell / "report.json", lambda value: value["uplink"].update(wer=0.0))),
            "missing coverage": ("speech_coverage_pct", alone(cell / "report.json", lambda value: value["uplink"].pop("speech_coverage_pct"))),
            "unlabelled score": ("no label for uplink.new", edit(cell / "report.json", lambda value: value["uplink"].update(new=1))),
            "edited index": ("does not match", lambda root: self.rewrite(root / "index.json", lambda value: value["cells"][str(self.impaired.path)]["uplink.wer"].update(median=0))),
        }

    def test_setup_ends_with_the_first_sound_to_arrive(self):
        rows = lambda *late: [dict(sample_10ms=at, latency_ms=value) for at, value in enumerate(late)]
        # Queued speech arrives in a burst, and dropped speech never does. Both got through 640 ms in.
        self.assertEqual(voice_bundle.first_heard(rows(640, 630, 625)), 640)
        self.assertEqual(voice_bundle.first_heard(rows(None, None, 620, 610.5)), 640)
        self.assertEqual(voice_bundle.first_heard(rows(None, 640, 620)), 640)
        self.assertIsNone(voice_bundle.first_heard(rows(None, None)))
        cold = next(cell for cell in self.cells if cell.profile == "cold-connect-200")
        metrics = voice.capture(self.good, cold, 1)[1]["metrics"]
        self.assertAlmostEqual(metrics["uplink.first_heard_ms"], 680)

    def test_errors_match_a_known_alignment(self):
        said = "it went into service august fifteenth".split()
        for heard, wrong in ((said, []), ([], [dict(word=at, heard=None) for at in range(6)]),
                             ("it went in service august fifteenth".split(), [dict(word=2, heard="in")]),
                             ("it went into service fifteenth".split(), [dict(word=4, heard=None)]),
                             ("so it went into service august fifteenth".split(), [dict(before=0, heard="so")])):
            with self.subTest(heard=heard):
                self.assertEqual(word_errors(said, heard), wrong)


class Runs(unittest.TestCase):
    def test_run_ids(self):
        self.assertEqual(run.started_at(RUN), "2020-01-01T00:00:00Z")
        for bad in ("latest", "../x", "2020-01-01T0000Z", "2020-13-01T0000Z-abcdef0", f"{RUN}/.."):
            with self.subTest(run_id=bad), self.assertRaises(ValueError):
                run.started_at(bad)
        with self.assertRaisesRegex(ValueError, "not measured at commit"):
            run.header(RUN, NEXT_COMMIT)

    def test_a_kept_run_can_be_uploaded_by_a_later_fix(self):
        # A git hook sets GIT_DIR, which would send these commits to the real repository.
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        with (tempfile.TemporaryDirectory() as temp, contextlib.chdir(temp), patch.dict(os.environ, environment, clear=True)):
            def commit(*options):
                main.git("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                         "commit", "-q", "--no-verify", "--allow-empty", "-m", "test", *options)
                return main.git("rev-parse", "HEAD")

            main.git("init", "-q")
            commit()
            measured = commit()
            run_id = f"2020-01-01T0000Z-{measured[:7]}"
            self.assertEqual(main.measured(run_id), measured)
            commit()
            self.assertEqual(main.measured(run_id), measured)
            Path("edited").touch()
            with self.assertRaisesRegex(ValueError, "local changes"):
                main.measured(run_id)
            Path("edited").unlink()
            main.git("checkout", "-q", f"{measured}~1")
            with self.assertRaisesRegex(ValueError, "does not contain"):
                main.measured(run_id)


class RunDiff(unittest.TestCase):
    path = "stack/scenario/sender"

    def description(self, name, coverage, quality):
        summary = {"video.frames_received_pct": coverage, "video.vmaf.mean": quality,
                   "video.freeze_pct": bundle.summarize([0, 1, 2]), run.BITRATE: bundle.summarize([10, 20, 30])}
        return dict(suite=run.SUITE, epoch=run.EPOCH, schema_version=run.SCHEMA_VERSION, run_id=name,
                    metrics=run.CATALOG["metrics"], adapters={"stack": dict(versions=dict(moq=name))},
                    cells={self.path: dict(status="ok", summary=summary)})

    def setUp(self):
        self.old = self.description(RUN, bundle.summarize([89, 90, 91]), bundle.summarize([60, 61, 62]))

    def test_incompatible(self):
        for key, value in (("suite", "voice"), ("epoch", run.EPOCH + 1), ("schema_version", run.SCHEMA_VERSION + 1)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                diff.compare(self.old, self.old | {key: value})

    def test_disjoint_and_paired(self):
        new = self.description(NEXT, bundle.summarize([70, 80, 82]), bundle.summarize([63, 64, 65]))
        result = diff.compare(self.old, new)
        self.assertEqual(result["component_pin_changes"], [dict(adapter="stack", component="moq", old=RUN, new=NEXT)])
        objective, = result["objective"]
        neutral, = result["neutral"]
        self.assertEqual((objective["change"], neutral["change"]), ("regression", "higher"))
        self.assertEqual(neutral["old"], self.old["cells"][self.path]["summary"]["video.vmaf.mean"])
        report = diff.markdown(result)
        header = report.split("### Component pin changes")[0]
        self.assertIn("With three seeds per run, about 1 in 10 unchanged continuous metrics will show disjoint ranges "
                      "by chance. A shift is not proof of a change or its cause.", header)
        table = report.split("### Neutral trade-off shifts")[1]
        for pair in ("video.frames_received_pct [89, 91] → [70, 82]", "video.freeze_pct [0, 2] → [0, 2]",
                     "link.bitrate_bps [10, 30] → [10, 30]"):
            self.assertIn(pair, table)
        self.assertEqual(diff.compare(new, self.old)["objective"][0]["change"], "improvement")

    def test_null_touching_and_overlapping(self):
        new = self.description(NEXT, bundle.summarize([91, 92, 93]), bundle.summarize([59, 60, 61]))
        result = diff.compare(self.old, new)
        self.assertEqual((result["objective"], result["neutral"]), ([], []))
        new["cells"][self.path]["summary"]["video.vmaf.mean"] = None
        self.assertEqual(diff.compare(self.old, new)["neutral"][0]["change"], "unmeasured")
        self.assertEqual(diff.compare(new, self.old)["neutral"][0]["change"], "measured")
        self.assertEqual(diff.compare(new, new)["neutral"], [])
        new["cells"][self.path] = dict(status="void", reason="No capture")
        result = diff.compare(self.old, new)
        self.assertEqual(result["objective"][0]["change"], "unmeasured")
        self.assertEqual(result["objective"][0]["cell_reason"], {"old": None, "new": "No capture"})
        self.assertEqual(result["neutral"][0]["change"], "unmeasured")
        self.assertIn("No capture", diff.markdown(result))


@unittest.skipUnless(graded_outages("nat-rebind"), "only Epoch 4 and later grade a call that never recovers")
class StagedRebind(unittest.TestCase):
    """The publisher asks of an outage what capture asked, from the same evidence."""

    MOVED, STUCK = CELLS = [next(cell for cell in voice.matrix() if (cell.adapter, cell.profile) == (name, "nat-rebind"))
                            for name in ("moq-js-direct", "ws-opus")]
    rewrite = Cases.rewrite

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "bundle"
        for module, name in Voice.modules:
            self.enterContext(patch.object(module, name, return_value=self.CELLS))
        synthetic_voice.bundle(self.root, marked=False)

    def test_each_call_says_what_became_of_its_address(self):
        for cell in self.CELLS:
            _, seed = voice.capture(self.root, cell, 1)
            backend = json.loads((self.root / cell.path / "1/backend.json").read_text())
            stuck = cell is self.STUCK
            with self.subTest(row=cell.adapter):
                self.assertEqual({key: seed[key] for key in ("rebinds", "rebind_ms", "rebind_detected_ms")},
                                 {key: backend[key] for key in ("rebinds", "rebind_ms", "rebind_detected_ms")})
                self.assertEqual((seed["rebinds"] == 0, seed["rebind_detected_ms"] is None), (stuck, stuck))
                self.assertEqual(seed["metrics"]["downlink.speech_coverage_pct"] == 0, stuck)

    def test_an_outage_needs_its_evidence(self):
        for file, field, change in (
                ("backend", "rebind_verified", lambda v: v.pop("rebind_verified")),
                ("backend", "rebind_ms", lambda v: v.update(rebind_ms=1)),
                ("backend", "rebind_detected_ms", lambda v: v.update(rebind_detected_ms=9000)),
                ("adapter", "rebind_detected_monotonic_ms", lambda v: v.pop("rebind_detected_monotonic_ms")),
                ("adapter", "never saw", lambda v: v["agent"].update(tts_handoff_ms=[1])),
                ("report", "audible reply", lambda v: v["downlink"].update(speech_coverage_pct=50)),
                ("presentation", "reply origin", lambda v: v["downlink"]["raw_timestamps"].update(audio=[{}])),
                ("adapter", "encoder_backend", lambda v: v.update(encoder_backend=None))):
            path = self.root / self.STUCK.path / f"1/{file}.json"
            kept = path.read_text()
            self.rewrite(path, change)
            with self.subTest(file=file, field=field), self.assertRaisesRegex(ValueError, field):
                voice.capture(self.root, self.STUCK, 1)
            path.unlink()
            path.write_text(kept)
        voice.capture(self.root, self.STUCK, 1)


if __name__ == "__main__":
    unittest.main()
