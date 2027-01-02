"""SYNTHETIC Voice data. Like synthetic.py, every number is drawn from a hash and says nothing about any transport."""

import array
import hashlib
import io
import json
import math
import tomllib
import wave
from functools import cache
from pathlib import Path

from grader.perceptual import AECMOS_MODEL, DNSMOS_MODEL
from grader.voice.normalize import TEXT_NORMALIZER_VERSION, normalize, word_errors
from grader.voice.recovery import graded_outages
from grader.voice.report import EPOCH, SCHEMA_VERSION, TURN_LOSS_MS
from runner.matrix import MOQ_REV
from runner.netns import IMPAIRED_IP, PEER_IP, REBOUND_IP, duration
from runner.flows import protocol
from runner.voice.bundle import CALLER_TICKS, index, metric_keys
from runner.voice.impairment import verify_impairment
from runner.voice.presentation import SPEAKER
from runner.voice.matrix import (
    TTS_SPEED, VOICE_ROWS, VoiceCell, impairment_steps, latency_budget, min_latency_budget, scenario_policy,
)
from . import run, voice
from .synthetic import NOTE, RUNS as AV_RUNS, draw, host_log, sound

matrix = voice.matrix
# Voice started later, so the suites' histories differ in length.
RUNS = AV_RUNS[1:]
SENTENCE = "Made up: book a table for four at seven on Friday, under the name Baker."
ENTITIES = ("four", "seven", "friday", "baker")
WORDS = normalize(SENTENCE)
# How long the sentence and the reply last.
LASTS = dict(up=CALLER_TICKS / 100, down=8)
ENCODED = 30_000
RATE = 8000


def stuck(cell: VoiceCell) -> bool:
    """Whether this row never leaves its old address, in an epoch that grades that. The agent then never replies."""
    return graded_outages(cell.profile) and VOICE_ROWS[cell.adapter].transport in ("websocket", "quic")


def noticed(cell: VoiceCell) -> float | None:
    """When this row's stack noticed that its address had changed, or None if it never did."""
    if stuck(cell):
        return None
    step, = [step for step in tomllib.loads(cell.profile_text(1))[scenario_policy(cell.profile)["direction"]]["steps"] if step.get("rebind")]
    return 1000 * duration(step["at"]) + 2347.678


def report(cell: VoiceCell, seed: int, salt: str, dead: bool) -> dict:
    """Make up scores whose word error rate matches a made-up transcript. Clean passes its gates."""
    kind, wobble = scenario_policy(cell.profile)["kind"], draw(cell, seed, salt)
    bad = 0 if kind == "clean" else draw(cell, 0, salt).random() * (0.7 + 0.3 * wobble.random())
    gone = len(WORDS) if dead else round(5 * bad**2)
    at = 0 if dead else wobble.randrange(len(WORDS) - gone + 1)
    heard = [*WORDS[:at], *(["mumble"] if 1 < gone < len(WORDS) else []), *WORDS[at + gone:]]
    wer = len(word_errors(WORDS, heard)) / len(WORDS)
    right = 100 * sum(word in heard for word in ENTITIES) / len(ENTITIES)
    trailing = 10 * round(100 * LASTS["up"] * gone / len(WORDS)) if at + gone == len(WORDS) else 0
    late = 80 + 2500 * wobble.random() * bad
    arrived = late if VOICE_ROWS[cell.adapter].browser_agent else min(late, 60 + late / 10)
    cut = trailing >= TURN_LOSS_MS

    def section(share):
        return dict(sound(1 - share, share == 0), speech_coverage_pct=100 * share,
                    silence_pct=100 * (1 - share), underruns=round(9 * (1 - share)))

    value = dict(
        schema_version=SCHEMA_VERSION, suite="voice", epoch=EPOCH, scenario=cell.profile, entities=ENTITIES,
        dnsmos_model_sha256=DNSMOS_MODEL[1], text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256="0" * 64, corpus_manifest_sha256="0" * 64,
        uplink=dict(section(1 - gone / len(WORDS)), wer=wer, entity_accuracy_pct=right, hypothesis=" ".join(heard).capitalize(),
                    intelligible_turn_pct=100.0 if wer <= 0.1 and right == 100 else 0.0,
                    trailing_lost_ms=trailing, end_of_turn_ms=None if cut else late, speech_arrived_ms=None if cut else arrived),
        downlink=dict(section(1 - 0.4 * bad), visqol_mos=4.6 - 2 * bad * wobble.random()))
    if kind == "nat-rebind":
        value["uplink"].update(rebind_words_lost=min(gone, 3), rebind_wer=min(gone, 3) / 3)
    if kind == "aec":
        value["aecmos_model_sha256"] = AECMOS_MODEL[1]
        value["aec"] = dict(aecmos_echo=4.6 - 3 * bad, aecmos_deg=4.3 - bad, erle_db=30 * (1 - bad), false_barge_in_rate_pct=60 * bad, double_talk_wer=bad, entity_accuracy_pct=100 * (1 - bad),
                            speech_coverage_pct=100 - 30 * bad)
    else:
        if SCHEMA_VERSION >= 21:
            # A dropout at the very start adds delay too: the first chunks can beat it.
            value["downlink"]["added_delay_ms"] = 1500 * bad * (0.7 + 0.3 * wobble.random())
        value["downlink"].update(ttfa_ms=100 + 900 * bad * wobble.random(), latency_ms=dict(p50=80 + 500 * bad, p95=90 + 1800 * bad, p99=100 + 2000 * bad))
    invent(value, kind, wobble)
    if stuck(cell):
        value["downlink"].update(section(0), underruns=0, visqol_mos=None, ttfa_ms=None, added_delay_ms=None, latency_ms=None)
    return value


def invent(value: dict, kind: str, wobble) -> dict:
    """Make up any other metric that this kind of scenario is scored on, within the bounds that the registry gives it."""
    for key in metric_keys(kind):
        metric = voice.CATALOG["metrics"][key]
        if metric.get("derived"):
            continue
        *sections, name = key.split(".")
        held = value
        for section in sections:
            held = held.setdefault(section, {})
        low = metric.get("min", 0)
        made_up = low + (metric.get("max", low + 1) - low) * wobble.random()
        held.setdefault(name, round(made_up) if metric["type"] == "integer" else made_up)
    return value


def aec_mode(cell: VoiceCell) -> str:
    """Name the echo canceller the way each real row does."""
    if scenario_policy(cell.profile)["kind"] != "aec":
        return "none"
    if cell.adapter.startswith("moq-js"):
        return "off" if EPOCH >= 4 else "browser-baseline"
    return "browser-default" if cell.adapter == "webrtc-livekit-sfu" else "libwebrtc-aec3 echoCancellation"


def pace(cell: VoiceCell, way: str) -> float:
    """How many times faster than it plays a turn goes out. A WebRTC track takes a reply only as fast as it plays."""
    return TTS_SPEED if way == "down" and VOICE_ROWS[cell.adapter].transport != "webrtc-udp" else 1


def manifest(cell: VoiceCell, marked: bool) -> dict:
    """Fill in the runtime observations the runner demands of this row."""
    row = VOICE_ROWS[cell.adapter]
    transport, codec, topology = row.transport, row.codec, row.topology
    policy, uncapped = scenario_policy(cell.profile), not row.can_cap_max
    floor = min_latency_budget(policy)
    applied_min = floor if (row.can_floor_min and (row.can_cap_max or floor > 0)) else None
    versions = {f"{role}.{key}": MOQ_REV if key in ("moq", "moq-relay") else "0.0.0"
                for role, components in (("caller", row.caller_components), ("agent", row.agent_components))
                for key in components}
    endpoint = dict(topology=topology, codec=codec, negotiated_codec=codec, channels=1,
                    sample_rate_hz=24_000 if codec == "pcm16" else 48_000, bitrate_bps=384_000 if codec == "pcm16" else 32_000,
                    min_latency_ms=applied_min,
                    max_latency_ms=None if uncapped else latency_budget(policy),
                    encoder_backend="synthetic encoder", decoder_backend="synthetic decoder",
                    opus_mode="voip" if cell.adapter in ("ws-opus", "webrtc-pion-p2p") else None)
    peers = [f"{IMPAIRED_IP}:40000"]
    if policy["kind"] == "nat-rebind" and not stuck(cell):
        peers.append(f"{REBOUND_IP}:40000")
    value = dict(
        **endpoint, adapter=cell.adapter, mode=cell.mode, transport=transport,
        encoded_bytes=dict(up=ENCODED, down=ENCODED), versions=versions, aec_mode=aec_mode(cell), media_interface="veth-c",
        hop=dict(local=peers[0], remote=f"{PEER_IP}:50000"),
        agent=dict(**endpoint, peer_history=peers, tts_handoff_ms=[20 * i / pace(cell, "down") for i in range(50 * LASTS["down"])]))
    if stuck(cell):
        value["encoded_bytes"]["down"] = 0
        value["decoder_backend"] = value["agent"]["encoder_backend"] = None
        value["agent"]["tts_handoff_ms"] = []
    if graded_outages(cell.profile):
        value["rebind_detected_monotonic_ms"] = noticed(cell)
    # Synthetic site fixtures use generated settings to satisfy the same schema. They are marked
    # synthetic and are never accepted as runtime adapter evidence.
    if EPOCH >= 4 and row.presentation == "browser" and policy["kind"] == "aec":
        value["capture_settings"] = {
            "echoCancellation": not cell.adapter.startswith("moq-js"),
            "noiseSuppression": not cell.adapter.startswith("moq-js"),
            "autoGainControl": not cell.adapter.startswith("moq-js"),
            "voiceIsolation": False,
            "channelCount": 1,
            "sampleRate": 48000,
        }
    if topology in ("relay", "sfu"):
        value["agent"]["server_pid"] = 4
    if row.presentation == "browser":
        value["presentation"] = {"device": "room"} if policy["kind"] == "aec" else {"audio_output_ms": SPEAKER["audio_output_ms"]}
    if uncapped and transport == "webrtc-udp":
        value["buffer_wait_ms"] = value["agent"]["buffer_wait_ms"] = [40]
    if transport == "webrtc-udp":
        sockets = [(IMPAIRED_IP, 0.0)]
        if policy["kind"] == "nat-rebind":
            sockets.append((REBOUND_IP, policy["rebind_ms"] + 2.0))
        if topology == "p2p":
            remote = value["hop"]["remote"]
            value["signaling"] = [dict(local=f"{ip}:40001", remote=remote, monotonic_ms=at) for ip, at in sockets]
            value["agent"]["signaling"] = [dict(local=remote, remote=f"{ip}:40001", monotonic_ms=at) for ip, at in sockets]
        else:
            value["signaling"] = [dict(local=None, remote=f"{PEER_IP}:7880", monotonic_ms=at) for _, at in sockets]
        tuned = cell.adapter == "webrtc-chrome-tuned"
        value["sdp_features"] = dict(red=tuned, inband_fec=True, dred=False, audio_nack=tuned)
        value["agent"]["sdp_features"] = value["sdp_features"].copy()
        if tuned:
            red = {"media_packets": 100, "redundant_packets": 100, "redundant_blocks": 100,
                   "packets": 100, "padding_packets": 0, "red_packets": 100, "malformed_packets": 0}
            value["red_media"] = red
            value["agent"]["red_media"] = red.copy()
    if transport == "webtransport":
        value["playout"] = dict(speaker_withdrawn_ms=0)
    if transport == "websocket":
        remote = value["hop"]["remote"]
        value["hop"]["local"] = peers[-1]
        value.update(tcp=value["hop"], connections=[dict(local=peer) for peer in peers])
        value["agent"]["tcp"] = dict(local=remote, remote=peers[-1])
    return value | ({"synthetic": NOTE} if marked else {})


def backend(cell: VoiceCell, seed: int) -> dict:
    """Fill in the kernel counters and steps that the runner's verdict needs."""
    profile = tomllib.loads(cell.profile_text(seed))
    steps = profile[scenario_policy(cell.profile)["direction"]].get("steps", [])
    counters = dict(tx_bytes=2 * ENCODED, qdisc=dict(kind="netem", bytes=2 * ENCODED, options={"seed": seed}))
    value = dict(
        backend="linux-netem", verify=True, exit_code=0, seed=seed, profile=cell.profile, endpoint=f"{PEER_IP}:50000",
        pids=dict(caller=2, agent=3),
        phase_evidence=[dict(phase=at, counter=at, at_s=duration(step["at"]), scheduled_ms=1000 * duration(step["at"]),
                             requested_ms=1000 * duration(step["at"]), timestamp_ms=1000 * duration(step["at"]) + 1)
                        for at, step in enumerate(steps)],
        rebinds=int(scenario_policy(cell.profile)["kind"] == "nat-rebind" and not stuck(cell)), raw=dict(up=counters, down=counters),
        veth=dict(up_bytes=2 * ENCODED, down_bytes=2 * ENCODED))
    for step, phase in zip(steps, value["phase_evidence"]):
        if step.get("loss") is not None:
            phase["loss_by_direction"] = {"up": step["loss"], "down": step["loss"]}
        if step.get("rebind"):
            phase.update(rebind=True, addresses=[REBOUND_IP], rebound_ms=phase["timestamp_ms"] + 1)
            value.update(anchor_ms=0, rebind_ms=phase["rebound_ms"], rebind_mode="veth-address-rotation")
            if EPOCH >= 4:
                value.update(rebind_verified=True, rebind_detected_ms=noticed(cell))
    proto = protocol(VOICE_ROWS[cell.adapter].transport)
    value["flows"] = [dict(local=ip + ":40000", remote=value["endpoint"], interface="veth-c", protocol=proto,
                           up=ENCODED, down=ENCODED, **({"established": True} if proto == "tcp" else {}))
                      for ip in ([IMPAIRED_IP, REBOUND_IP] if value["rebinds"] else [IMPAIRED_IP])]
    policy = scenario_policy(cell.profile)
    if "start_offsets_ms" in policy:
        lost, restored = value["phase_evidence"]
        value["anchor_ms"], restored["scheduled_ms"] = 0, lost["timestamp_ms"] + policy["blackout_ms"]
        restored["requested_ms"], restored["timestamp_ms"] = restored["scheduled_ms"], restored["scheduled_ms"] + 1
    if policy["kind"] == "downlink-blackout":
        value["blackout"] = dict(
            {key: dict(bytes=0, packets=0) for key in ("loss_start_offered", "loss_end_delivered")},
            loss_end_offered=dict(bytes=2 * ENCODED, packets=1), end_delivered=dict(bytes=2 * ENCODED, packets=1), drops=1)
    return value


@cache
def gap(profile: str, way: str, speed: float, seed: int) -> tuple[float, float]:
    """Which part of a turn can't get through, in seconds. Never, for a scenario that drops nothing of it."""
    policy = scenario_policy(profile)
    if policy["kind"] == "cold-connect" and way == "up":
        return 0, 3 * policy["rtt_ms"] / 1000
    if policy["direction"] != way or "blackout_ms" not in policy:
        return math.inf, math.inf
    start, end = (speed * duration(step["at"]) for step in impairment_steps(policy, seed))
    return start, end


@cache
def timeline(profile: str, way: str, speed: float, seed: int, dead: bool) -> tuple[bytes, float]:
    """Make up one story per scenario: the first half of a dropout is lost, and the rest comes late and catches up."""
    (start, end), echo, seconds = gap(profile, way, speed, seed), scenario_policy(profile)["kind"] == "aec", LASTS[way]
    rows, matched = [], 0
    # An echo timeline goes on while the reply does.
    for tick in range(round(100 * (seconds + (echo and way == "up")))):
        at = tick / 100
        lost = dead or start <= at < (start + end) / 2 or at >= seconds
        matched += not lost
        behind = max(0, end - at if at < end else 0, (end - start) / 2 - max(0, at - end) / 4) if at >= start else 0
        rows.append(json.dumps(dict(schema_version=SCHEMA_VERSION, suite="voice", epoch=EPOCH, sample_10ms=tick,
                                    latency_ms=None if lost or (echo and way == "down") else 80 + 1000 * behind, matched=not lost)))
    return ("\n".join(rows) + "\n").encode(), 100 * matched / (100 * seconds)


@cache
def conversation(profile: str, way: str, speed: float, seed: int, silent: bool = False) -> bytes:
    """Beep once per word on the left. The right hears the same a little later, minus what the dropout took."""
    (start, end), seconds = gap(profile, way, speed, seed), LASTS[way]
    count = round(RATE * seconds)
    samples, beat = array.array("h", bytes(4 * (count + RATE))), LASTS["up"] / len(WORDS)
    for sample in range(count):
        at = sample / RATE
        if at % beat < 0.6 * beat:
            level = int(6000 * math.sin(2 * math.pi * (300 + 40 * (at // beat)) * at))
            samples[2 * sample] = level
            if not silent and not start <= at < end:
                samples[2 * (sample + RATE // 10) + 1] = level
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setparams((2, 2, RATE, 0, "NONE", ""))
        file.writeframes(samples.tobytes())
    return output.getvalue()


def bundle(root: Path, salt: str = "", marked: bool = True):
    """Write a full matrix that passes every check, except that marked data can never be published."""
    completed, shared = {}, {}

    def write(path: Path, key, make):
        """Generate and hash each distinct body once, giving each seed its own regular file."""
        if (path.name, key) not in shared:
            body = make()
            body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            shared[path.name, key] = body, hashlib.sha256(body).hexdigest()
        body, digest = shared[path.name, key]
        path.write_bytes(body)
        # index() rereads each file and rejects any mismatch.
        completed.setdefault((cell, seed), {})[path.name] = digest

    # Exercise a completely lost turn on one seed, even as the scenario list changes.
    # Draw the row by hash and keep it separate from the missing, void and failed cells.
    cells = list(matrix())
    outage = max((cell for cell in cells if cell.profile == "blackout-1500-end"),
                 key=lambda cell: draw(cell, 0, salt).random(), default=None)
    for cell in cells:
        policy, profile = scenario_policy(cell.profile), cell.profile
        row = VOICE_ROWS[cell.adapter]
        observed = manifest(cell, marked)
        downlink = dict(plane="user", source=row.presentation, device=SPEAKER)
        if policy["kind"] == "aec":
            downlink = dict(plane="room", source="room", observed=observed["presentation"])
        elif row.presentation == "browser":
            downlink["observed"] = observed["presentation"]
        else:
            downlink.update(applied=dict(audio_output_ms=SPEAKER["audio_output_ms"]),
                            raw_timestamps=dict(origin_ms=0, audio=[]))
        end_ms = round(1000 * sum(LASTS.values()))
        for seed in voice.SEEDS:
            path = root / cell.path / str(seed)
            path.mkdir(parents=True)
            dead = cell == outage and seed == voice.SEEDS[0]
            scores = report(cell, seed, salt, dead)
            write(path / "adapter.json", cell, lambda: observed)
            write(path / "backend.json", (profile, seed, row.transport), lambda: backend(cell, seed))
            write(path / "impairment.report.json", (profile, seed, row.transport), lambda: verify_impairment(
                path / "backend.json", direction=policy["direction"], encoded_bytes=ENCODED, profile=profile, seed=seed,
                require_rebind=policy["kind"] == "nat-rebind", require_live_reply=policy["kind"] == "downlink-blackout").as_dict())
            write(path / "presentation.json", downlink["source"], lambda: dict(
                uplink=dict(plane="agent", source="hand-off"), downlink=downlink, active_ms=[0, end_ms]))
            write(path / "transcript.json", (cell, seed), lambda: dict(
                reference=SENTENCE, hypothesis=scores["uplink"]["hypothesis"], entities=ENTITIES, text_normalizer_version=TEXT_NORMALIZER_VERSION,
                asr_model_sha256=scores["asr_model_sha256"], corpus_manifest_sha256=scores["corpus_manifest_sha256"]))
            write(path / "profile.toml", (profile, seed), lambda: cell.profile_text(seed))
            for way, log, sound in (("up", "voice-timeline.jsonl", "conversation.wav"), ("down", "reply-timeline.jsonl", "reply.wav")):
                speed = pace(cell, way)
                lost = gap(profile, way, speed, seed)
                gone = dead if way == "up" else stuck(cell)
                rows, coverage = timeline(profile, way, speed, seed, gone)
                scores[way + "link"]["audio_coverage_pct"] = coverage
                write(path / log, (profile, lost, gone), lambda: rows)
                write(path / sound, (lost, gone), lambda: conversation(profile, way, speed, seed, gone))
            write(path / "report.json", (cell, seed), lambda: scores)
            write(path / "host.jsonl", (cell, seed), lambda: host_log(cell, seed, row.topology, 0, sum(LASTS.values())))
            write(path / "wire_bytes_series.jsonl", None, lambda: "".join(
                json.dumps(dict(timestamp_ms=at, up_bytes=2 * ENCODED * at // end_ms,
                                down_bytes=2 * ENCODED * at // end_ms)) + "\n" for at in range(0, end_ms + 1, 10)))
    (root / "index.json").write_text(json.dumps(index(root, completed)))


def made(output: Path, run_id: str, commit: str) -> tuple:
    """Make one marked run, and say where each cell's evidence is. The newest run shows every kind of gap."""
    cells = list(matrix())
    root = output / "voice-bundles" / run_id
    bundle(root, salt=run_id)
    captures = {cell: {seed: voice.capture(root, cell, seed)[1] for seed in voice.SEEDS} for cell in cells}
    gaps = {}
    if run_id == RUNS[-1][0]:
        for cell, status, reason in ((cells[3], "missing", "Not in this run"),
                                     (next(cell for cell in cells if cell.profile == "blackout-1500-mid"), "void", "SYNTHETIC: contended host"),
                                     (cells[-3], "failed", "SYNTHETIC: adapter exited early")):
            gaps[cell] = dict(status=status, reason=reason)
            del captures[cell]
    return (voice.describe(captures, gaps, run_id, commit, "synthetic", run.machine()),
            {cell: root / cell.path for cell in captures})


def made_all(output: Path) -> list:
    """Build every synthetic Voice run in one process so the conversation() cache stays warm."""
    return [made(output, *each) for each in RUNS]
