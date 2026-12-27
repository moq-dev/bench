"""Run one end of a MoQ call with the flake's stock `moq` and `moq-relay`."""

import argparse
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
import wave
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from urllib.request import urlopen

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from grader.audio import RATE, STEP, write_wav  # noqa: E402
from grader.y4m import FPS, Video  # noqa: E402

TOOLS = Path(os.environ["BENCH_MOQ_NATIVE"])
BROADCAST = "bench.hang"
# The halving ladder of the SFU rows. `--rendition` takes the share of pixels.
LADDER = ("--rendition", "low=0.0625", "--rendition", "mid=0.25")
# Outlasts the deepest profile queue. The player leaving ends it early.
LINGER = "15s"
LOG = ("info,moq_net::lite::publisher=debug,moq_net::lite::subscriber=debug,"
       "moq_tokio::failover=debug,moq_tokio::quic::backend=debug")


def publish(path, value):
    """Rename into place so the other role never reads a partial file."""
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(value))
    partial.rename(path)


def await_file(path):
    """Block until the other role publishes the file, or the runner stops this one."""
    while not path.exists():
        time.sleep(0.005)
    return json.loads(path.read_text())


def monotonic(wall_ms, clocks):
    """Convert wall-clock ms with (wall, monotonic) readings that bracket them."""
    wall, mono = np.array(clocks).T
    if abs(np.ptp(wall - mono)) > STEP * 1000 / RATE:
        raise ValueError("the wall clock stepped during the capture")
    return np.asarray(wall_ms) + np.interp(wall_ms, wall, mono - wall)


def now():
    """Read the wall and monotonic clocks together, in ms."""
    return time.time_ns() / 1e6, time.monotonic_ns() / 1e6


class Process:
    """One stock binary, observed through the log it writes."""

    def __init__(self, stack, name, work, *command):
        self.name, self.path = name, work / f"{name}.log"
        self.output = work / f"{name}.out"
        # A stray MOQ_* setting would change the run without showing in the command.
        env = {key: value for key, value in os.environ.items() if not key.startswith("MOQ_")}
        with self.path.open("wb") as log, self.output.open("wb") as out:
            self.child = stack.enter_context(subprocess.Popen(
                list(map(str, command)), stdin=subprocess.DEVNULL, stdout=out, stderr=log,
                env={**env, "RUST_LOG": LOG, "NO_COLOR": "1"}))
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


def moq(stack, name, work, connection, *stage):
    return Process(stack, name, work, TOOLS / "bin/moq", *connection, "--broadcast", BROADCAST, *stage)


def listening(ip):
    """Bind QUIC alone, on this role's own address."""
    return ("--listen", f"{ip}:0", "--listen-tls-generate", "localhost", "--auth-public", "")


def dialing(ip, port, bind):
    """Offer raw QUIC alone. The namespaces hold no other host to authenticate."""
    return ("--connect", f"moqt://{ip}:{port}", "--connect-bind", f"{bind}:0",
            "--connect-tls-insecure", "--connect-websocket-enabled=false")


def demand(stack, port, *, stdout=subprocess.DEVNULL):
    """Keep the lower rungs wanted on the uplink without decoding or forwarding them over the veth."""
    connection = dialing("127.0.0.1", port, "127.0.0.1")
    env = {key: value for key, value in os.environ.items() if not key.startswith("MOQ_")}
    exporters = {}
    # Both @moq/publish and moq import --rendition publish under video/.
    for rung in ("video/low", "video/mid"):
        command = [TOOLS / "bin/moq", *connection, "--broadcast", BROADCAST,
                   "export", "--video-name", rung, "--audio", "off", "h264"]
        child = stack.enter_context(subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=stdout))
        stack.callback(stop_export, child)
        exporters[rung] = child
    return exporters


def verify_demand(exporters):
    """Check before releasing the publisher. A closed broadcast can itself fail an export."""
    for rung, child in exporters.items():
        if (status := child.poll()) is not None:
            raise RuntimeError(f"{rung} exporter exited before clip end (status {status})")


def watch_demand(exporters, timing, control):
    """Start native reporting on first output and watch both exporters through the last picture."""
    with ExitStack() as stack:
        def alarm(at_ms):
            fd = os.timerfd_create(time.CLOCK_MONOTONIC)
            stack.callback(os.close, fd)
            os.timerfd_settime(fd, flags=os.TFD_TIMER_ABSTIME, initial=at_ms / 1000)
            return fd

        # The CLI ticks every second from process start, independently of frame 0.
        # A bandwidth-limited mid rung may never emit. In that case open the
        # reader at the first media-second boundary so it still sees the rest.
        first = alarm(timing["origin_ms"] + 1000)
        end = alarm(timing["last_frame_ms"])
        exits = set()
        for child in exporters.values():
            fd = os.pidfd_open(child.pid)
            stack.callback(os.close, fd)
            exits.add(fd)
        events = exits | {first, end}
        pipes = {child.stdout.fileno() for child in exporters.values()}
        pending = pipes.copy()
        sink = stack.enter_context(open(os.devnull, "wb"))
        while True:
            ready = set(select.select(events | pipes, [], [])[0])
            if ready & exits:
                verify_demand(exporters)
            for fd in ready & pipes:
                # moq export h264 flushes each access unit. Discard its bytes
                # in the kernel without parsing or decoding the video.
                if os.splice(fd, sink.fileno(), sys.maxsize):
                    pending.discard(fd)
                else:
                    pipes.remove(fd)
            if first in events and (not pending or first in ready or end in ready):
                publish(control / "report-ready", {})
                events.remove(first)
            if end in ready:
                return


def stop_export(child):
    if child.poll() is None:
        child.terminate()
    child.wait()


def session(process):
    """Read what a dialing process negotiated, and with what."""
    address = process.find(r"failover: connected addr=(\S+)")[1].replace("[::ffff:", "").replace("]", "")
    connected = process.find(r"client: connected version=(\S+) transport=(\S+)")
    return dict(address=address, version=connected[1], transport=connected[2])


def hop(args, process):
    """Pair the dialed address with the socket the kernel and the listener both saw."""
    remote = session(process)["address"]
    seen = await_file(args.control_dir / "accepted.json")
    # QUIC binds unconnected UDP sockets. A second dial can still be open,
    # so require the exact source port the listener accepted.
    table = subprocess.check_output(["ss", "-Huan", "src", args.local_ip], text=True).splitlines()
    locals_ = [line.split()[3] for line in table]
    local = seen["remote"]
    if seen["local"] != remote or locals_.count(local) != 1:
        raise ValueError(f"dialed {remote} from sockets {locals_}, but the listener saw {seen}")
    return dict(local=local, remote=remote)


def accept(args, listener, port):
    """Report the impaired role's address as it reached this end's socket."""
    remote = listener.find(rf"accepted host=\S* ip=({re.escape(args.peer_ip)}:\d+) ")[1]
    seen = dict(local=f"{args.local_ip}:{port}", remote=remote)
    publish(args.control_dir / "accepted.json", seen)
    return seen


def reports(process):
    """Read a publisher's cumulative media report, one snapshot a second."""
    return [json.loads(line) for line in process.output.read_text().splitlines()]


def estimates(log):
    """List the send estimates a listening publisher's encoders followed. Its report omits them."""
    rates = [int(rate) for rate in re.findall(r"inbound send estimate .*rate=Some\(Rate\((\d+)", log)]
    if not rates:
        raise ValueError("the listener reported no send estimate")
    return rates


def ladder(final, catalog):
    """Join the live catalog with what the publisher sent of each video rendition."""
    video = sorted(catalog["video"]["renditions"].items(), key=lambda item: item[1]["codedWidth"])
    return dict(
        catalog_renditions=[dict(name=name, codec=entry["codec"], width=entry["codedWidth"],
                                 height=entry["codedHeight"]) for name, entry in video],
        active_renditions=[dict(name=name, frames_sent=sent["frames"], bytes_sent=sent["bytes"])
                           for name, _ in video if (sent := final["renditions"][name]).get("frames")],
    )


def send(args, stack, work, connection):
    """Start the publisher, which holds frame 0 until the player subscribes."""
    if "--listen" not in connection:
        # Its media report is read here rather than across the impaired link.
        connection = (*connection, *listening("127.0.0.1"))
    return moq(stack, "publisher", work, connection, "import", "--linger", LINGER, "--report",
               "raw", "--software", "--demand", "--metrics", work / "start.ndjson",
               *(LADDER if args.relay else ()), "--video-file", args.input_video, "--audio-file", args.input_audio)


def playback_start(publisher):
    """Read the first picture and sample's Unix time in microseconds."""
    path = publisher.path.with_name("start.ndjson")
    # import raw creates the file before demand and flushes one line when playback starts.
    while True:
        exited = publisher.child.poll() is not None
        if path.exists():
            with path.open() as metrics:
                line = metrics.readline()
            if line.endswith("\n"):
                break
        if exited:
            raise RuntimeError(f"publisher exited before writing its start metrics\n{publisher.tail()}")
        time.sleep(0.005)
    record = json.loads(line)
    if record.get("type") != "start":
        raise ValueError(f"expected a publisher start record, got {record}")
    try:
        return int(record["clock"]) + int(record["pts"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"publisher start has no usable wall clock, got {record}") from error


def start(args, publisher):
    """Stamp the origin from the publisher's flushed file-playback start record."""
    origin = monotonic(playback_start(publisher) / 1000, [now()])
    timing = dict(origin_ms=float(origin))
    if args.relay and args.mode == "sender":
        # The stamped tracks have the same duration. Read just the WAV header
        # so indexing the Y4M cannot delay the lower-rung subscriptions.
        with wave.open(str(args.input_audio), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
        timing["last_frame_ms"] = float(origin) + (duration - 1 / FPS) * 1000
    publish(args.control_dir / "origin.json", timing)


def report(stack, work, publisher):
    """Follow the publisher's media report. As a stage of its own process, its end would cut the linger short."""
    ip, port = publisher.find(r"listening addr=(\S+):(\d+)").groups()
    return moq(stack, "report", work, dialing(ip, port, ip), "export", "report")


def sent(args, publisher, reader):
    """Describe the finished publish from its own log and report."""
    reader.wait()
    # The runner bounds one role outliving the other, but not both waiting on a broadcast that is gone.
    while not (args.control_dir / "received").exists():
        if publisher.child.poll() is not None:
            raise RuntimeError("the publisher ended before the player had everything")
        time.sleep(0.005)
    publisher.child.send_signal(signal.SIGINT)
    publisher.wait()
    encoders = set(re.findall(r'encoding the video file encoder="([^"]+)"', publisher.path.read_text()))
    encoder, = encoders
    timeline = reports(reader)
    final = timeline[-1]
    audio, = [entry for name, entry in final["renditions"].items() if name.endswith(".opus")]
    return dict(encoder=encoder, publisher_reports=timeline, audio_bitrate_bps=audio["bitrate"],
                opus_mode=None), final


def decoded(shown, video, relay):
    """The size each picture was decoded at, before the player scaled it to the file's."""
    if [frame["index"] for frame in shown] != list(range(len(video))):
        raise ValueError("captured frames do not match the player's metrics")
    if relay and (video.width, video.height) != (1280, 720):
        raise ValueError(f"the relay's ladder tops out at 1280x720, but the file is {video.width}x{video.height}")
    return [(frame["width"], frame["height"]) for frame in shown]


def play(args, stack, work, connection):
    delay = ()
    min_ms = getattr(args, "min_latency_ms", None)
    max_ms = getattr(args, "max_latency_ms", None)
    # `moq play` supports `auto` or a fixed duration (no bounded auto yet: moq#13803).
    if min_ms is not None and min_ms == max_ms:
        delay = ("--delay", f"{min_ms}ms")
    return moq(stack, "player", work, connection, "play", *delay, "--output-video", args.output_video,
               "--output-audio", work / "stereo.wav", "--metrics", work / "metrics.ndjson")


def received(args, player, work, clocks, restamped=False):
    """Turn the player's files and metrics into the grader's capture contract.

    A browser publisher restamps each picture as it captures it, so only a file's stamps sit on its frame grid.
    """
    player.wait()
    publish(args.control_dir / "received", {})
    clocks = [*clocks, now()]
    *shown, played = map(json.loads, (work / "metrics.ndjson").read_text().splitlines())
    origin = await_file(args.control_dir / "origin.json")["origin_ms"]

    video = Video(args.output_video)
    sizes = decoded(shown, video, args.relay)
    # Both ends must agree on when frame 0 was captured, whichever frames arrived.
    grid = 1000 / FPS
    ages = monotonic([(played["clock"] + frame["pts"]) / 1000 for frame in shown], clocks) - origin
    drift = np.abs((ages + grid / 2) % grid - grid / 2)
    slack = STEP * 1000 / RATE
    if not len(ages) or ages[0] < -slack or (not restamped and np.max(drift) > slack):
        first_age = f"{ages[0]:.3f} ms" if len(ages) else "n/a"
        max_drift = f"{np.max(drift):.3f} ms" if len(ages) else "n/a"
        raise ValueError(
            "media timestamps disagree with origin.json: "
            f"picture count={len(ages)}, first picture age={first_age}, max drift={max_drift}"
        )

    with wave.open(str(work / "stereo.wav"), "rb") as file:
        if (file.getnchannels(), file.getsampwidth(), file.getframerate()) != (2, 2, RATE):
            raise ValueError("expected stereo 48 kHz PCM16 from the player")
        pcm = np.frombuffer(file.readframes(file.getnframes()), "<i2").reshape(-1, 2)
    # The player's file starts with the player, which waits in silence for the publisher.
    begun = float(monotonic(played["audio"]["start"] / 1000, clocks))
    early = max(0, int(np.ceil((origin - begun) * RATE / 1000)))
    if np.any(pcm[:early]):
        raise ValueError("audio played before the origin")
    # The mono source is sent as stereo, whose channels differ by a few LSB where the player conceals.
    write_wav(args.output_audio, np.round(pcm[early:].mean(axis=1)).astype("<i2"))

    args.timestamps_out.write_text(json.dumps(dict(
        origin_ms=origin,
        video=[dict(capture_ms=float(at), width=width, height=height) for at, (width, height)
               in zip(monotonic([frame["wall"] / 1000 for frame in shown], clocks), sizes, strict=True)],
        audio=[dict(sample=0, capture_ms=begun + early * 1000 / RATE)] if len(pcm) > early else [],
    )))
    codec = played["video"]["codec"]
    result = dict(
        video_codec="h264" if codec.startswith(("avc1.", "avc3.")) else codec,
        h264_profile=codec.partition(".")[2].lower(),
        audio_codec=played["audio"]["codec"],
        decoder=played["video"]["decoder"], audio_decoder=played["audio"]["decoder"],
        decoded_sizes=dict(Counter(f"{width}x{height}" for width, height in sizes)),
        player=played,
    )
    min_ms = getattr(args, "min_latency_ms", None)
    max_ms = getattr(args, "max_latency_ms", None)
    if min_ms is not None or max_ms is not None:
        fixed = min_ms if min_ms is not None and min_ms == max_ms else None
        result["latency_budget"] = dict(
            requested_min_ms=min_ms,
            requested_max_ms=max_ms,
            applied_min_ms=fixed,
            applied_max_ms=fixed,
        )
    return result


def relay_bytes(metrics):
    """Read the media payload the relay has sent to its subscribers."""
    with urlopen(f"http://{metrics}/metrics") as response:
        text = response.read().decode()
    return int(re.search(r'^moq_relay_bytes_total\{(?=[^}]*role="publisher")[^}]*\} (\d+)', text, re.M)[1])


def fetch_catalog(stack, work, connection):
    process = moq(stack, "catalog", work, connection, "fetch", "catalog.json")
    process.wait()
    return json.loads(process.output.read_text())


def run(args, stack, work):
    direction = "up" if args.mode == "sender" else "down"
    control = args.control_dir
    clocks = [now()]
    relay = None

    if args.role == "impaired":
        connection = dialing(args.peer_ip, await_file(control / "ready.json")["port"], args.local_ip)
    elif args.relay:
        relay = Process(stack, "relay", work, TOOLS / "bin/moq-relay", *listening("0.0.0.0"),
                        "--internal-listen", "127.0.0.1:0")
        metrics = relay.find(r'listening addr=(\S+) kind="internal"')[1]
        port = int(relay.find(r'listening addr=\S+:(\d+) kind="quic"')[1])
        connection = dialing("127.0.0.1", port, "127.0.0.1")
        publish(control / "ready.json", dict(port=port))
    else:
        connection = listening(args.local_ip)

    endpoint = (send if args.sending else play)(args, stack, work, connection)
    if args.role == "peer" and not args.relay:
        port = int(endpoint.find(r"listening addr=\S+:(\d+)")[1])
        publish(control / "ready.json", dict(port=port))

    manifest = dict(adapter=args.adapter, mode=args.mode)
    # Both binaries come from one immutable store path, stamped with its source revision.
    revision = (TOOLS / "revision").read_text()
    manifest["versions"] = {"moq": revision, **({"moq-relay": revision} if relay else {})}
    if args.role == "impaired":
        manifest["hop"] = hop(args, endpoint)
    else:
        manifest["accepted"] = accept(args, relay or endpoint, port)
    if args.role == "impaired" or args.relay:
        link = session(endpoint)
        manifest.update(transport=link["transport"], moq_version=link["version"])
        # Only a relay forwards, and it says what it is in its SETUP.
        peer = endpoint.find(r'received peer setup .*implementation: Some\("([^"/]+)')[1]
        manifest["topology"] = "relay" if peer == "moq-relay" else "direct"

    if args.sending:
        start(args, endpoint)
        if args.relay and direction == "up":
            await_file(control / "report-ready")
        reader = report(stack, work, endpoint)
    if relay:
        manifest["server_pid"] = relay.child.pid
        timing = await_file(control / "origin.json")
        # Let the real player release frame 0 before adding demand.
        if direction == "up":
            exporters = demand(stack, port, stdout=subprocess.PIPE)
        catalog = fetch_catalog(stack, work, connection)
        publish(control / "catalog.json", catalog)
        if direction == "up":
            watch_demand(exporters, timing, control)

    if args.sending:
        observed, final = sent(args, endpoint, reader)
        manifest.update(observed)
        if args.relay:
            manifest["ladder"] = ladder(final, await_file(control / "catalog.json"))
        # The relay, not the publisher, offers the media to an impaired receiver.
        if not (args.relay and direction == "down"):
            manifest["encoded_bytes"] = {direction: sum(r.get("bytes", 0) for r in final["renditions"].values())}
    else:
        manifest.update(received(args, endpoint, work, clocks))
    if relay:
        await_file(control / "received")
        if direction == "down":
            manifest["encoded_bytes"] = {direction: relay_bytes(metrics)}
    args.manifest_out.write_text(json.dumps(manifest, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter", choices=["moq-native-direct", "moq-native-relay"], required=True)
    parser.add_argument("--role", choices=["impaired", "peer"], required=True)
    parser.add_argument("--mode", choices=["sender", "receiver"], required=True)
    for name in ("local-ip", "peer-ip"):
        parser.add_argument("--" + name, required=True)
    for name in ("control-dir", "manifest-out"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("input-video", "input-audio", "output-video", "output-audio", "timestamps-out"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--min-latency-ms", type=int)
    parser.add_argument("--max-latency-ms", type=int)
    args = parser.parse_args()
    args.relay = args.adapter == "moq-native-relay"
    args.sending = (args.role == "impaired") == (args.mode == "sender")
    inputs = args.input_video, args.input_audio
    outputs = args.output_video, args.output_audio, args.timestamps_out
    if not all(inputs if args.sending else outputs) or any(outputs if args.sending else inputs):
        parser.error("wrong media paths for this role")
    work = args.manifest_out.parent / f"moq-{args.role}"
    work.mkdir()
    with ExitStack() as stack:
        run(args, stack, work)


if __name__ == "__main__":
    main()
