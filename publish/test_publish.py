"""A run reaches latest.json only when every cell passed, and is never overwritten."""

import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from grader.report import EPOCH, SCHEMA_VERSION
from runner.matrix import GROUPS, ROWS, SEEDS, matrix
from runner import bundle
from . import __main__ as main
from . import run, synthetic
from .__main__ import LATEST, folder, gap, lay_out, preview, publish, pull
from .store import Bucket

RUN, COMMIT = "2020-01-01T0000Z-abcdef0", "abcdef0" + "0" * 33
NEXT, NEXT_COMMIT = "2020-02-01T0000Z-abcdef1", "abcdef1" + "0" * 33
HOST = dict(cpu="Test CPU", arch="x86_64", cores=8, kernel="7.0.0")
FULL = list(matrix())
# One of each topology on Clean and one impaired profile. Uploading all 210 cells per case would take minutes.
CELLS = [cell for cell in FULL if cell.scenario in ("clean", "low-bw")
         and cell.adapter in ("webrtc-chrome-p2p", "webrtc-livekit-sfu", "moq-native-relay")]
IMPAIRED = next(cell for cell in CELLS if cell.scenario == "low-bw")


def shrink(test):
    """Make CELLS the whole matrix until the test ends."""
    for module in (bundle, main, run, synthetic):
        patcher = patch.object(module, "matrix", return_value=CELLS)
        patcher.start()
        test.addClassCleanup(patcher.stop)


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


class FullMatrix(unittest.TestCase):
    """The real matrix, checked without uploading."""

    def test_every_cell_is_required(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            synthetic.bundle(root, marked=False)
            captures, files = run.check(root)
            self.assertEqual((list(captures), len(files)), (FULL, len(FULL) * len(SEEDS) * 8))
            self.assertEqual(len(run.describe(captures, {}, RUN, COMMIT, "published", HOST)["cells"]), len(FULL))
            for cell in (FULL[0], FULL[-1], *(next(cell for cell in FULL if cell.adapter == name) for name in ROWS)):
                path = root / cell.path / str(SEEDS[-1])
                path.rename(root / "aside")
                with self.subTest(cell=cell), self.assertRaisesRegex(ValueError, f"{cell.path}/3: missing evidence"):
                    run.check(root)
                (root / "aside").rename(path)


class Publish(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shrink(cls)
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.good = Path(temp.name) / "good"
        synthetic.bundle(cls.good, marked=False)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        server = ThreadingHTTPServer(("127.0.0.1", 0), S3)
        server.objects, server.log, server.lock, server.outage, server.locked = {}, [], threading.Lock(), None, False
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(), server.server_close()))
        self.server = server
        with patch.dict(os.environ, R2_ACCESS_KEY_ID="id", R2_SECRET_ACCESS_KEY="secret"):
            self.bucket = Bucket(f"http://127.0.0.1:{server.server_port}", "test")

    def copy(self):
        """Hard link the good bundle, so a test must replace a file rather than edit it."""
        root = self.root / "bundle"
        shutil.copytree(self.good, root, copy_function=os.link)
        return root

    def rewrite(self, path, change):
        """Replace one JSON file with an edited copy."""
        value = json.loads(path.read_text())
        change(value)
        path.unlink()
        path.write_text(json.dumps(value))

    def reindex(self, root):
        """Let index.json agree with edited evidence, as if the runner had missed the problem."""
        completed = {(cell, seed): run.fingerprint(root / cell.path / str(seed)) for cell in CELLS for seed in SEEDS}
        (root / "index.json").unlink()
        (root / "index.json").write_text(json.dumps(run.index(root, completed)))

    def held(self, key):
        return json.loads(self.server.objects[f"/test/{key}"])

    def test_catalog_covers_the_matrix(self):
        self.assertEqual(list(run.CATALOG["metrics"]), sorted(run.KEYS, key=list(run.CATALOG["metrics"]).index))
        self.assertEqual(set(run.CATALOG["metrics"]), set(run.KEYS))
        self.assertEqual(run.CATALOG["adapters"].keys(), ROWS.keys())
        self.assertEqual(run.CATALOG["suites"].keys(), GROUPS.keys())
        self.assertEqual(set(run.CATALOG["scenarios"]), {f"{group}/{name}" for group in GROUPS for name in GROUPS[group]})
        # Scores that only cover what arrived must name what did not.
        for key, needs in (("video.vmaf.mean", {"video.frames_received_pct", "video.freeze_pct"}),
                           ("video.vmaf.p05", {"video.frames_received_pct", "video.freeze_pct"}),
                           ("audio.visqol_mos", {"audio.audio_coverage_pct", "audio.silence_pct"})):
            self.assertLessEqual(needs, set(run.CATALOG["metrics"][key]["with"]))

    def test_publish_twice(self):
        publish(self.good, self.bucket, RUN, COMMIT, HOST)
        latest = self.held(LATEST)
        self.assertEqual([entry["run_id"] for entry in latest["runs"]], [RUN])
        description = self.held(latest["runs"][0]["run"])
        self.assertEqual((description["epoch"], description["schema_version"], description["kind"]), (EPOCH, SCHEMA_VERSION, "published"))
        self.assertEqual(Counter(cell["status"] for cell in description["cells"].values()), {"ok": len(CELLS)})
        index = json.loads((self.good / "index.json").read_text())
        self.assertEqual({path: cell["summary"] for path, cell in description["cells"].items()}, index["cells"])
        # Every listed file is there with its hash, and nothing else is.
        prefix = f"/test/{folder(RUN)}/"
        listing = self.held(f"{folder(RUN)}/files.json")
        self.assertEqual({prefix + name for name in listing} | {prefix + "files.json", f"/test/{LATEST}"}, self.server.objects.keys())
        for name, entry in listing.items():
            body = self.server.objects[prefix + name]
            self.assertEqual((len(body), hashlib.sha256(body).hexdigest()), (entry["bytes"], entry["sha256"]))

        # A repeat changes nothing. A later run leaves the first one alone.
        before = dict(self.server.objects)
        publish(self.good, self.bucket, RUN, COMMIT, HOST)
        self.assertEqual(self.server.objects, before)
        publish(self.good, self.bucket, NEXT, NEXT_COMMIT, HOST)
        self.assertEqual([entry["run_id"] for entry in self.held(LATEST)["runs"]], [NEXT, RUN])
        self.assertEqual({key: self.server.objects[key] for key in before if key != f"/test/{LATEST}"},
                         {key: value for key, value in before.items() if key != f"/test/{LATEST}"})
        with self.assertRaisesRegex(ValueError, "not newer"):
            publish(self.good, self.bucket, "2020-01-15T0000Z-abcdef0", COMMIT, HOST)

        pull(self.bucket, self.root / "site")
        self.assertEqual(sorted(path.name for path in (self.root / "site").rglob("*.json")), [LATEST, "run.json", "run.json"])

    def test_before_the_first_run_the_site_gets_an_empty_list(self):
        pull(self.bucket, self.root / "site")
        self.assertEqual([path.name for path in (self.root / "site").rglob("*.json")], [LATEST])
        self.assertEqual(json.loads((self.root / "site" / LATEST).read_text())["runs"], [])
        self.assertEqual(self.server.objects, {})

    def test_an_existing_run_is_never_overwritten(self):
        publish(self.good, self.bucket, RUN, COMMIT, HOST)
        before = dict(self.server.objects)
        other = self.root / "other"
        synthetic.bundle(other, salt="other", marked=False)
        for self.server.locked in (False, True):
            with self.subTest(locked=self.server.locked), self.assertRaisesRegex(FileExistsError, "already published"):
                publish(other, self.bucket, RUN, COMMIT, HOST)
            self.assertEqual(self.server.objects, before)

    def test_an_interrupted_upload_is_not_a_run(self):
        self.server.locked = True
        for outage in ("comparison.mp4", "index.json", "run.json", LATEST):
            with self.subTest(outage=outage):
                self.server.objects.clear()
                self.server.outage = outage
                with self.assertRaises(Exception):
                    publish(self.good, self.bucket, RUN, COMMIT, HOST)
                self.assertNotIn(f"/test/{LATEST}", self.server.objects)
                # The same bundle finishes the job.
                self.server.outage = None
                publish(self.good, self.bucket, RUN, COMMIT, HOST)
                self.assertEqual(self.held(LATEST)["runs"][0]["run_id"], RUN)

    def test_check_refuses_what_upload_would(self):
        def command(*arguments, commit=COMMIT):
            printed = io.StringIO()
            with (patch("sys.argv", ["publish", *map(str, arguments)]), patch.object(main, "measured", return_value=commit),
                  patch.object(main, "Bucket", return_value=self.bucket), contextlib.redirect_stdout(printed)):
                main.main()
            return printed.getvalue()

        def check(root, commit=COMMIT):
            return command("check", root, commit=commit)

        named = self.root / RUN
        shutil.copytree(self.good, named, copy_function=os.link)
        self.assertEqual(json.loads(check(named)), run.machine())
        with self.assertRaisesRegex(ValueError, "not measured at commit"):
            check(named, NEXT_COMMIT)
        # The host that uploads may be another one, so it needs the measuring host's own description.
        host = self.root / "host.json"
        for text in ("{}", "[]", json.dumps(HOST | dict(cores="8")), json.dumps(HOST | dict(name="extra")),
                     json.dumps(HOST | dict(cpu="x" * 101)), json.dumps(HOST | dict(cpu="two\nlines"))):
            host.write_text(text)
            with self.subTest(host=text), self.assertRaisesRegex(ValueError, "of the host that measured"):
                command("upload", named, host)
        self.assertEqual(self.server.log, [])
        host.write_text(json.dumps(HOST))
        command("upload", named, host)
        self.assertEqual(self.held(f"{folder(RUN)}/run.json")["host"], HOST)
        self.server.log.clear()
        shutil.rmtree(named)
        synthetic.bundle(named)
        with self.assertRaisesRegex(ValueError, "synthetic"):
            check(named)
        self.assertEqual(self.server.log, [])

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

    def test_a_racing_publisher_keeps_its_run(self):
        read = self.bucket.read

        def race(key):
            found = read(key)
            self.server.objects[f"/test/{LATEST}"] = b'{"runs":[]}'
            return found

        with patch.object(self.bucket, "read", race), self.assertRaisesRegex(Exception, "PreconditionFailed"):
            publish(self.good, self.bucket, RUN, COMMIT, HOST)
        self.assertEqual(self.held(LATEST), dict(runs=[]))

    def test_an_incomplete_run_never_updates_latest(self):
        """Bend one cell per case. Each must stop the publisher before it sends a byte."""
        cell, clean = IMPAIRED.path / "2", CELLS[0].path / "2"

        def edit(path, change):
            return lambda root: (self.rewrite(root / path, change), self.reindex(root))

        def voided(manifest):
            manifest["encoded_bytes"] = {IMPAIRED.direction: 3_000_000}

        cases = {
            "missing seed": ("missing evidence", lambda root: shutil.rmtree(root / cell)),
            "missing cell": ("missing evidence", lambda root: shutil.rmtree(root / IMPAIRED.path)),
            "missing file": ("missing evidence", lambda root: (root / cell / "comparison.mp4").unlink()),
            "missing adapter": ("missing evidence", lambda root: shutil.rmtree(root / IMPAIRED.adapter)),
            "unfinished matrix": ("no index.json", lambda root: (root / "index.json").unlink()),
            "voided: media bypassed the link": ("bypassed", edit(cell / "adapter.json", voided)),
            "voided: fallback transport": ("expected transport", edit(cell / "adapter.json", lambda value: value.update(transport="websocket"))),
            "voided: wrong seed": ("wrong impairment", edit(cell / "impairment.report.json", lambda value: value.update(seed=1))),
            "voided: no verdict": ("does not support", edit(cell / "impairment.report.json", lambda value: value.pop("verdict"))),
            "voided: changed version": ("changed versions", edit(cell / "adapter.json", lambda value: value["versions"].update(extra="1.2.3"))),
            "voided: wrong presentation": ("wrong plane", edit(cell / "presentation.json", lambda value: value.update(plane="decoder"))),
            "failed: Clean picture": ("requires video.vmaf", edit(clean / "report.json", lambda value: value["video"].update(vmaf=dict(mean=69, p05=60)))),
            "failed: Clean frames": ("frames_received", edit(clean / "report.json", lambda value: value["video"].update(frames_received_pct=97))),
            "failed: Clean startup": ("time_to_720p", edit(clean / "report.json", lambda value: value["startup"].update(time_to_720p_ms=None))),
            "other schema": ("schema_version", lambda root: self.rewrite(root / cell / "report.json", lambda value: value.update(schema_version=SCHEMA_VERSION + 1))),
            "edited index": ("does not match", lambda root: self.rewrite(root / "index.json", lambda value: value["cells"][str(IMPAIRED.path)]["video.freeze_pct"].update(median=0))),
            "extra file": ("unexpected files", lambda root: (root / "notes.txt").write_text("hello")),
            "extra file in a cell": ("unexpected files", lambda root: (root / cell / "video.y4m").write_text("hello")),
            "synthetic data": ("synthetic", lambda root: [self.rewrite(path, lambda value: value.update(synthetic=synthetic.NOTE)) for path in root.rglob("adapter.json")] and self.reindex(root)),
        }
        publish(self.good, self.bucket, RUN, COMMIT, HOST)
        for name, (reason, bend) in cases.items():
            with self.subTest(case=name):
                root = self.copy()
                bend(root)
                before, sent = dict(self.server.objects), len(self.server.log)
                with self.assertRaisesRegex(ValueError, reason):
                    publish(root, self.bucket, NEXT, NEXT_COMMIT, HOST)
                self.assertEqual((self.server.objects, len(self.server.log)), (before, sent))
                shutil.rmtree(root)

    def test_lip_sync_is_gated(self):
        """Every seed is far out of sync, so no reading of the Clean lip sync gate may pass it."""
        root = self.copy()
        for seed in SEEDS:
            self.rewrite(root / CELLS[0].path / str(seed) / "report.json", lambda value: value["av_sync"].update(lip_sync_ms=dict(p50=90, p95=95)))
        self.reindex(root)
        with self.assertRaisesRegex(ValueError, "lip sync"):
            publish(root, self.bucket, RUN, COMMIT, HOST)

    def test_run_ids(self):
        self.assertEqual(run.started_at(RUN), "2020-01-01T00:00:00Z")
        for bad in ("latest", "../x", "2020-01-01T0000Z", "2020-13-01T0000Z-abcdef0", f"{RUN}/.."):
            with self.subTest(run_id=bad), self.assertRaises(ValueError):
                run.started_at(bad)
        with self.assertRaisesRegex(ValueError, "not measured at commit"):
            publish(self.good, self.bucket, RUN, NEXT_COMMIT, HOST)
        self.assertEqual(self.server.objects, {})

    def test_preview_shows_every_gap(self):
        diagnostic = self.root / "diagnostic"
        ran = [cell for cell in CELLS if cell.adapter == IMPAIRED.adapter]
        shutil.copytree(self.good / IMPAIRED.adapter, diagnostic / IMPAIRED.adapter)
        cell, state = gap(f"{ran[-1].path}=void:contended host")
        shutil.rmtree(diagnostic / cell.path / "3")
        preview(self.root / "site", [diagnostic], {cell: state}, RUN, COMMIT)
        description = json.loads((self.root / "site" / folder(RUN) / "run.json").read_text())
        self.assertEqual(description["kind"], "preview")
        self.assertEqual(Counter(value["status"] for value in description["cells"].values()),
                         dict(ok=len(ran) - 1, void=1, missing=len(CELLS) - len(ran)))
        self.assertEqual(description["cells"][str(cell.path)], state)
        self.assertTrue((self.root / "site" / folder(RUN) / ran[0].path / "1/comparison.mp4").is_file())
        with self.assertRaises(FileExistsError):
            lay_out(self.root / "site", description, {})


if __name__ == "__main__":
    unittest.main()
