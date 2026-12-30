"""Re-verify a Voice bundle from its own evidence and describe it in one JSON file.

The Voice twin of run.py. It checks every seed again with the Voice runner's own functions, except for two things
whose inputs are not published: the capture clocks, and the synthesizer's own events.
"""

import json
import tomllib
from pathlib import Path

from grader.voice import registry
from grader.voice.normalize import TEXT_NORMALIZER_VERSION, normalize, word_errors
from grader.voice.recovery import graded_outages, unrecovered
from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from runner import host
from runner.voice.bundle import clean, fingerprint, index
from runner.voice.contract import read_json, rebound_ms, verify_adapter, verify_flows
from runner.voice.impairment import verify_impairment
from runner.voice.matrix import (
    POLICY as VOICE_POLICY, TTS_SPEED, VOICE_ROWS, VOICE_SEEDS, VoiceCell,
    gated, latency_budget, min_latency_budget, scenario_policy, voice_matrix, voice_profiles,
)
from . import resources, run

SUITE, LATEST, SEEDS = "voice", "voice-latest.json", list(VOICE_SEEDS)
# The schema that each epoch's runs have.
EPOCHS = {epoch.number: epoch.schema_version for epoch in registry.EPOCHS.values()}
CATALOG = json.loads((Path(__file__).parent / "voice.json").read_text()) | dict(metrics=registry.metrics(SCHEMA_VERSION))
KINDS = {group["kind"]: name for name, group in CATALOG["groups"].items()}
matrix = voice_matrix


def folder(epoch: int) -> str:
    """Name the folder that holds an epoch's runs."""
    return f"runs/voice-epoch-{epoch}"


FOLDER = folder(EPOCH)


def keys(kind: str) -> list[str]:
    """List the metrics that a kind of scenario is scored on."""
    return [key for key, metric in CATALOG["metrics"].items()
            if registry.applies(metric, kind)]


def first_heard(rows: list[dict]) -> float | None:
    """Return when any of the caller's sound first reached the agent, in ms after the caller started to talk.

    A cold caller talks and dials at once, so this is the setup time, measured the same way for every stack.
    """
    return min((10 * row["sample_10ms"] + row["latency_ms"] for row in rows if row["latency_ms"] is not None), default=None)


def scores(report: dict, kind: str, rows: list[dict]) -> dict:
    """Read every metric of this kind of scenario, and refuse a score that no label explains."""
    found = {"uplink.first_heard_ms": first_heard(rows)} if kind == "cold-connect" else {}
    for section in ("uplink", "downlink", "aec"):
        for name, value in report.get(section, {}).items():
            nested = value if isinstance(value, dict) else {None: value}
            found.update({".".join(filter(None, (section, name, inner))): each for inner, each in nested.items()})
    wanted = [key for key in keys(kind) if not key.startswith("resources.")]
    extra = [key for key, value in found.items() if value is not None and key not in wanted and key not in registry.UNSHOWN]
    if extra:
        raise ValueError(f"no label for {', '.join(extra)}")
    values = {}
    for key in wanted:
        # A distribution is null as a whole when nothing arrived.
        value = found.get(key, found.get(key.rpartition(".")[0], KeyError))
        if value is KeyError:
            raise ValueError(f"missing {key}")
        if value is not None and type(value) not in (int, float):
            raise ValueError(f"invalid {key}")
        values[key] = value
    return values


def script(transcript: dict) -> dict:
    """Describe what the caller says: the sentence, its words as the grader counts them, and which of those are key."""
    words = normalize(transcript["reference"])
    key = set()
    for entity in transcript["entities"]:
        phrase = normalize(entity["text"] if isinstance(entity, dict) else entity)
        for at in range(len(words) - len(phrase) + 1):
            if words[at:at + len(phrase)] == phrase:
                key.update(range(at, at + len(phrase)))
    return dict(text=transcript["reference"], words=words, key=sorted(key))


def capture(root: Path, cell: VoiceCell, seed: int, *, preview=False) -> tuple[dict, dict]:
    """Check one seed's evidence again. Return its file hashes and what to say about it."""
    path, policy, row = root / cell.path / str(seed), scenario_policy(cell.profile), VOICE_ROWS[cell.adapter]
    kind, direction = policy["kind"], policy["direction"]
    with run.judging(cell, seed):
        hashes, (backend, impairment, presentation, report, transcript) = run.evidence(
            root, path, fingerprint, cell.profile_text(seed),
            "backend.json", "impairment.report.json", "presentation.json", "report.json", "transcript.json", preview=preview)
        host.verify_log(path / "host.jsonl", VOICE_POLICY["min_idle_pct"])
        rebind = kind == "nat-rebind"
        manifest = verify_adapter(path / "adapter.json", row, mode=cell.mode, max_latency_ms=latency_budget(policy),
                                  min_latency_ms=min_latency_budget(policy),
                                  expected_remote=backend["endpoint"], expected_interface="veth-c",
                                  require_rebind=rebind, rebind_at_ms=rebound_ms(backend) if rebind else None,
                                  nonrecovery=unrecovered(backend, read_json(path / "adapter.json", "adapter manifest")))
        verdict = verify_impairment(path / "backend.json", direction=direction, encoded_bytes=manifest.encoded_bytes[direction],
                                    profile=cell.profile, seed=seed, require_rebind=rebind,
                                    require_live_reply=kind == "downlink-blackout")
        verify_flows(manifest, backend, row, policy)
        if verdict.as_dict() != impairment:
            raise ValueError("impairment.report.json does not support its verdict")
        # In `aec` a browser may play into the simulated room, whose sound its microphone hears.
        allowed = [("user", row.presentation), *([("room", "room")] if kind == "aec" else [])]
        if (presentation["uplink"]["plane"] != "agent"
                or (presentation["downlink"]["plane"], presentation["downlink"]["source"]) not in allowed):
            raise ValueError("presentation.json names the wrong plane or source")
        validate(report)
        if (report["epoch"], report["schema_version"], report["scenario"]) != (EPOCH, SCHEMA_VERSION, cell.profile):
            raise ValueError("report.json has another epoch, schema_version or scenario")
        rows = [json.loads(line) for line in (path / "voice-timeline.jsonl").read_text().splitlines()]
        reply = (path / "reply-timeline.jsonl").read_text().splitlines()
        values = scores(report, kind, rows)
        pids = backend["pids"]
        values.update(resources.measure(path, dict(caller=pids["caller"], agent=pids["agent"]), "agent",
                                        manifest.raw["agent"].get("server_pid"), presentation["active_ms"]))
        if gated(cell.profile):
            clean(report)
        caller, heard = script(transcript), normalize(transcript["hypothesis"])
        wrong = word_errors(caller["words"], heard)
        if (transcript["text_normalizer_version"] != TEXT_NORMALIZER_VERSION or transcript["hypothesis"] != report["uplink"]["hypothesis"]
                or abs(len(wrong) / len(caller["words"]) - values["uplink.wer"]) > 1e-9):
            raise ValueError("report.json's word error rate does not match transcript.json")
    raw = manifest.raw
    # Older epochs void a call that never recovers, and did not ask when its stack noticed.
    change = {key: backend[key] for key in ("rebinds", "rebind_ms", "rebind_detected_ms")} if graded_outages(cell.profile) else {}
    return hashes, dict(
        **change,
        metrics=values, heard=transcript["hypothesis"], errors=wrong, hop=manifest.hop,
        codec=dict(name=manifest.codec, sample_rate_hz=manifest.sample_rate_hz, bits_per_second=raw["bitrate_bps"],
                   opus_mode=raw["opus_mode"]),
        encoder=raw["encoder_backend"], decoder=raw["decoder_backend"],
        min_latency_ms=manifest.min_latency_ms,
        budget_ms=manifest.max_latency_ms if row.budgeted else None,
        webrtc=raw.get("sdp_features"), canceller=raw["aec_mode"], presentation=presentation["downlink"]["source"],
        encoded_bytes=manifest.encoded_bytes, impaired_bytes=verdict.impaired_bytes, versions=manifest.versions,
        caller=caller, seconds=None if kind in ("aec", "barge-in") else len(rows) / 100,
        reply_seconds=len(reply) / 100, synthetic="synthetic" in raw)


def check(root: Path) -> tuple[dict[VoiceCell, dict[int, dict]], dict[str, str]]:
    """Accept only a complete, passing matrix. Return every capture and every file's hash."""
    return run.complete(root, matrix(), SEEDS, capture, index)


def link(config: dict) -> dict:
    """Spell out one direction of a profile in plain units, with what each step loses."""
    plain = run.link({**config, "steps": ()})
    return dict(plain, steps=[
        dict(at_s=run.duration(step["at"]), bits_per_second=step.get("bits_per_second", plain["bits_per_second"]),
             loss_pct=100 * step["loss"] if "loss" in step else plain["loss_pct"], new_address=step.get("rebind", False))
        for step in config.get("steps", ())])


def seconds(ms: int) -> str:
    """Say a budget or a dropout the way people do."""
    return f"{ms} ms" if ms < 1000 else f"{ms / 1000:g} s"


PLACES = {"early": "at the start", "start": "at the start", "mid": "in the middle", "end": "at the end"}


def scenario(name: str) -> dict:
    """Describe one test: its link each way, and the settings that set it apart from others of its kind."""
    policy = scenario_policy(name)
    kind, budget = policy["kind"], latency_budget(policy)
    links = {}
    for seed in SEEDS:
        profile = tomllib.loads(VoiceCell(next(iter(VOICE_ROWS)), name).profile_text(seed))
        links[str(seed)] = {way: link(profile.get(way, {})) for way in ("up", "down")}
    offsets = policy.get("start_offsets_ms")
    if offsets is not None:
        starts = [each[policy["direction"]]["steps"][0]["at_s"] for each in links.values()]
        when = (f"{min(starts):g} to {max(starts):g} s in, at a different moment for each seed." if len(set(starts)) > 1
                else f"{starts[0]:g} s in." if starts[0] else "with its first speech.")
    if kind == "uplink-blackout":
        gone, place = seconds(policy["blackout_ms"]), PLACES[policy["placement"]]
        text = dict(label=f"{gone} dropout {place}",
                    about=f"Both directions lose every packet for {gone}, {place} of the sentence." + (f" It starts {when}" if offsets else ""))
    elif kind == "downlink-blackout":
        gone = seconds(policy["blackout_ms"])
        place = f"{PLACES[policy['placement']]} of" if "placement" in policy else "in"
        text = dict(label=f"{gone} dropout {place} the reply", about=f"Both directions lose every packet for {gone}, starting {when if offsets else 'half a second in.'}")
    elif kind == "cold-connect":
        text = dict(label=f"{policy['rtt_ms']} ms round trip", about=f"The caller starts talking and dialing at once, {policy['rtt_ms']} ms away.")
    else:
        text = dict(CATALOG["scenarios"][kind])
    if "max_latency_ms" in policy:
        text["label"] += f", {seconds(budget)} max latency"
    facts = {key: policy[key] for key in ("blackout_ms", "start_ms", "placement", "rtt_ms") if key in policy}
    if offsets is not None:
        facts["seed_start_offsets_ms" if policy["direction"] == "up" else "seed_after_ttfa_offsets_ms"] = offsets
        facts["seed_links"] = links
    return dict(text, kind=kind, direction=policy["direction"], min_latency_ms=min_latency_budget(policy),
                budget_ms=budget, **facts,
                metrics=keys(kind), links=links[str(SEEDS[0])])


def groups(scenarios: dict) -> dict:
    """Sort the scenarios into the catalog's groups, leaving out a group this epoch has no scenario for."""
    def order(name):
        # Where a reply drops is in the policy alone.
        facts = {**scenario_policy(name), **scenarios[name]}
        return [facts.get(key) or 0 for key in ("blackout_ms", "rtt_ms", "start_ms", "after_ttfa_ms", "budget_ms")]

    found = {name: [] for name in CATALOG["groups"]}
    for name in sorted(scenarios, key=order):
        found[KINDS[scenarios[name]["kind"]]].append(name)
    return {name: dict(label=group["label"], about=group["about"], scenarios=found[name])
            for name, group in CATALOG["groups"].items() if found[name]}


def shared(captures: dict, key: str):
    """Return what every capture agrees on, taking it out of each."""
    values = [value for seeds in captures.values() for seed in seeds.values() if (value := seed.pop(key)) is not None]
    if any(value != values[0] for value in values):
        raise ValueError(f"captures disagree on {key}")
    return values[0] if values else None


def describe(captures: dict[VoiceCell, dict[int, dict]], gaps: dict[VoiceCell, dict], run_id: str, commit: str, kind: str,
             host: dict, seeds: list[int] = SEEDS, contention_reruns=None) -> dict:
    """Build run.json, giving every cell of the matrix either numbers or the reason it has none."""
    contention_reruns = [] if contention_reruns is None else contention_reruns
    run.validate_contention_reruns(contention_reruns)
    captures = {cell: {seed: dict(captures[cell][seed]) for seed in seeds} for cell in captures}
    caller = shared(captures, "caller")
    lengths = dict(caller=shared(captures, "seconds"), reply=shared(captures, "reply_seconds"))
    cells, versions = run.tabulate(matrix(), captures, gaps, kind)
    scenarios = {name: scenario(name) for name in voice_profiles()}
    used = {key for each in scenarios.values() for key in each["metrics"]}
    metrics = {key: registry.describe(metric) for key, metric in CATALOG["metrics"].items() if key in used}
    present = groups(scenarios)
    return dict(
        run.header(run_id, commit), suite=SUITE, kind=kind, epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=seeds,
        contention_reruns=list(contention_reruns), host=host,
        caller=dict(caller or {}, seconds=lengths["caller"]), reply=dict(seconds=lengths["reply"], speed=TTS_SPEED),
        metrics=metrics, tables=registry.tables(metrics), columns=registry.columns(SCHEMA_VERSION), groups=present, scenarios=scenarios,
        adapters={name: dict(CATALOG["adapters"][name], budgeted=row.budgeted, transport=row.transport,
                             codec=row.codec, topology=row.topology, versions=versions.get(name))
                  for name, row in VOICE_ROWS.items()},
        notes=[note for note in CATALOG["notes"]
               if set(note.get("groups", present)) & present.keys() and set(note.get("metrics", metrics)) & metrics.keys()],
        cells=cells)
