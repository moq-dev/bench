"""Re-verify a Voice bundle from its own evidence and describe it in one JSON file.

The Voice twin of run.py. It checks every seed again with the Voice runner's own functions, except for two things
whose inputs are not published: the capture clocks, and the synthesizer's own events.
"""

import json
import tomllib
from pathlib import Path

from grader.voice.normalize import TEXT_NORMALIZER_VERSION, normalize
from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from runner.bundle import summarize
from runner.voice.bundle import clean, fingerprint, index
from runner.voice.contract import VoiceAdapter, verify_adapter
from runner.voice.impairment import verify_impairment
from runner.voice.matrix import (
    POLICY, TTS_SPEED, UNBUDGETED, VOICE_ADAPTERS, VOICE_SEEDS, VoiceCell,
    latency_budget, min_latency_budget, scenario_policy, voice_matrix, voice_profiles,
)
from . import run

SUITE, LATEST, FOLDER, SEEDS = "voice", "voice-latest.json", f"runs/voice-epoch-{EPOCH}", list(VOICE_SEEDS)
CATALOG = json.loads((Path(__file__).parent / "voice.json").read_text())
KINDS = {group["kind"]: name for name, group in CATALOG["groups"].items()}
# In report.json but not worth a row: a repeat of the transcript, and inputs to other scores.
UNSHOWN = {"uplink.hypothesis", "aec.far_end_only_windows", "aec.double_talk_rms"}
matrix = voice_matrix


def keys(kind: str) -> list[str]:
    """List the metrics that a kind of scenario is scored on."""
    return [key for key, metric in CATALOG["metrics"].items()
            if kind in metric.get("kinds", [kind]) and kind not in metric.get("not", [])]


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
    wanted = keys(kind)
    extra = [key for key, value in found.items() if value is not None and key not in wanted and key not in UNSHOWN]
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


def errors(said: list[str], heard: list[str]) -> list[dict]:
    """Align two transcripts and list where they differ, in order. As many as the grader's word error rate counts."""
    rows = [list(range(len(heard) + 1))]
    for i, word in enumerate(said, 1):
        row = [i]
        for j, other in enumerate(heard, 1):
            row.append(min(row[-1] + 1, rows[-1][j] + 1, rows[-1][j - 1] + (word != other)))
        rows.append(row)
    found, i, j = [], len(said), len(heard)
    while i or j:
        if i and j and rows[i][j] == rows[i - 1][j - 1] + (said[i - 1] != heard[j - 1]):
            i, j = i - 1, j - 1
            if said[i] != heard[j]:
                found.append(dict(word=i, heard=heard[j]))
        elif i and rows[i][j] == rows[i - 1][j] + 1:
            i -= 1
            found.append(dict(word=i, heard=None))
        else:
            # Heard before word i, which is nothing the caller said.
            j -= 1
            found.append(dict(before=i, heard=heard[j]))
    return found[::-1]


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


def capture(root: Path, cell: VoiceCell, seed: int) -> tuple[dict, dict]:
    """Check one seed's evidence again. Return its file hashes and what to say about it."""
    path, policy, row = root / cell.path / str(seed), scenario_policy(cell.profile), VoiceAdapter(cell.adapter, *VOICE_ADAPTERS[cell.adapter])
    kind, direction = policy["kind"], policy["direction"]
    try:
        hashes = fingerprint(path)
        extra = {file.name for file in path.iterdir()} - hashes.keys()
        if extra:
            raise ValueError(f"unexpected files: {sorted(extra)}")
        backend, impairment, presentation, report, transcript = (
            json.loads((path / name).read_text())
            for name in ("backend.json", "impairment.report.json", "presentation.json", "report.json", "transcript.json"))
        if (path / "profile.toml").read_text() != cell.profile_text(seed):
            raise ValueError("profile.toml is not this cell's profile")
        manifest = verify_adapter(path / "adapter.json", row, mode=cell.mode, max_latency_ms=latency_budget(policy),
                                  min_latency_ms=min_latency_budget(policy),
                                  expected_remote=backend["endpoint"], expected_interface="veth-c")
        verdict = verify_impairment(path / "backend.json", direction=direction, encoded_bytes=manifest.encoded_bytes[direction],
                                    profile=cell.profile, seed=seed, require_rebind=kind == "nat-rebind",
                                    require_live_reply=kind == "downlink-blackout")
        if verdict.as_dict() != impairment:
            raise ValueError("impairment.report.json does not support its verdict")
        # In `aec` a browser may play into the simulated room, whose sound its microphone hears.
        allowed = [("user", row.presentation), *([("room", "room")] if kind == "aec" else [])]
        if (presentation["uplink"]["plane"] != "agent"
                or (presentation["downlink"]["plane"], presentation["downlink"]["source"]) not in allowed):
            raise ValueError("presentation.json names the wrong plane or source")
        validate(report)
        if report["schema_version"] != SCHEMA_VERSION or report["scenario"] != cell.profile:
            raise ValueError("report.json has another schema_version or scenario")
        rows = [json.loads(line) for line in (path / "voice-timeline.jsonl").read_text().splitlines()]
        reply = (path / "reply-timeline.jsonl").read_text().splitlines()
        values = scores(report, kind, rows)
        if kind == "clean":
            clean(report)
        caller, heard = script(transcript), normalize(transcript["hypothesis"])
        wrong = errors(caller["words"], heard)
        if (transcript["text_normalizer_version"] != TEXT_NORMALIZER_VERSION or transcript["hypothesis"] != report["uplink"]["hypothesis"]
                or abs(len(wrong) / len(caller["words"]) - values["uplink.wer"]) > 1e-9):
            raise ValueError("report.json's word error rate does not match transcript.json")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError(f"{cell.path}/{seed}: {error}") from error
    raw = manifest.raw
    return hashes, dict(
        metrics=values, heard=transcript["hypothesis"], errors=wrong, hop=manifest.hop,
        codec=dict(name=manifest.codec, sample_rate_hz=manifest.sample_rate_hz, bits_per_second=raw["bitrate_bps"]),
        encoder=raw["encoder_backend"], decoder=raw["decoder_backend"],
        min_latency_ms=manifest.min_latency_ms,
        budget_ms=None if cell.adapter in UNBUDGETED else manifest.max_latency_ms,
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


def scenario(name: str) -> dict:
    """Describe one test: its link each way, and the settings that set it apart from others of its kind."""
    policy = scenario_policy(name)
    kind, budget = policy["kind"], latency_budget(policy)
    profile = tomllib.loads(VoiceCell(next(iter(VOICE_ADAPTERS)), name).profile_text(SEEDS[0]))
    if kind in ("uplink-blackout", "uplink-pareto"):
        gone, place = seconds(policy["blackout_ms"]), {"early": "at the start", "mid": "in the middle", "end": "at the end"}[policy["placement"]]
        text = dict(label=f"{gone} dropout {place}",
                    about=f"Everything the caller sends is lost for {gone}, {place} of the sentence.")
        if kind == "uplink-pareto":
            text["label"] += f", {seconds(budget)} budget"
    elif kind == "downlink-blackout":
        gone = seconds(policy["blackout_ms"])
        text = dict(label=f"{gone} dropout in the reply", about=f"Everything the agent sends is lost for {gone}, starting half a second in.")
    elif kind == "cold-connect":
        text = dict(label=f"{policy['rtt_ms']} ms round trip", about=f"The caller starts talking and dialing at once, {policy['rtt_ms']} ms away.")
    else:
        text = CATALOG["scenarios"][name]
    facts = {key: policy[key] for key in ("blackout_ms", "start_ms", "placement", "rtt_ms") if key in policy}
    return dict(text, kind=kind, direction=policy["direction"], min_latency_ms=min_latency_budget(policy),
                budget_ms=budget, **facts,
                metrics=keys(kind), links={way: link(profile.get(way, {})) for way in ("up", "down")})


def groups(scenarios: dict) -> dict:
    """Sort the scenarios into the catalog's groups, leaving out a group this epoch has no scenario for."""
    order = lambda name: [scenarios[name].get(key) or 0 for key in ("blackout_ms", "rtt_ms", "start_ms", "budget_ms")]
    found = {name: [] for name in CATALOG["groups"]}
    drop = lambda each: (each.get("blackout_ms"), each.get("start_ms"))
    swept = {drop(each) for each in scenarios.values() if each["kind"] == "uplink-pareto"}
    for name in sorted(scenarios, key=order):
        each = scenarios[name]
        found[KINDS[each["kind"]]].append(name)
        # A dropout test is also the default budget's point in the sweep of that dropout.
        if each["kind"] == "uplink-blackout" and drop(each) in swept:
            found[KINDS["uplink-pareto"]].append(name)
    return {name: dict(label=group["label"], about=group["about"], scenarios=found[name])
            for name, group in CATALOG["groups"].items() if found[name]}


def shared(captures: dict, key: str):
    """Return what every capture agrees on, taking it out of each."""
    values = [value for seeds in captures.values() for seed in seeds.values() if (value := seed.pop(key)) is not None]
    if any(value != values[0] for value in values):
        raise ValueError(f"captures disagree on {key}")
    return values[0] if values else None


def describe(captures: dict[VoiceCell, dict[int, dict]], gaps: dict[VoiceCell, dict], run_id: str, commit: str, kind: str,
             host: dict, seeds: list[int] = SEEDS) -> dict:
    """Build run.json, giving every cell of the matrix either numbers or the reason it has none."""
    captures = {cell: {seed: dict(captures[cell][seed]) for seed in seeds} for cell in captures}
    caller = shared(captures, "caller")
    lengths = dict(caller=shared(captures, "seconds"), reply=shared(captures, "reply_seconds"))
    cells, versions = run.tabulate(matrix(), captures, gaps, kind)
    scenarios = {name: scenario(name) for name in voice_profiles()}
    used = {key for each in scenarios.values() for key in each["metrics"]}
    metrics = {key: {name: value for name, value in metric.items() if name not in ("kinds", "not")}
               for key, metric in CATALOG["metrics"].items() if key in used}
    present = groups(scenarios)
    return dict(
        run.header(run_id, commit), suite=SUITE, kind=kind, epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=seeds, host=host,
        caller=dict(caller or {}, seconds=lengths["caller"]), reply=dict(seconds=lengths["reply"], speed=TTS_SPEED),
        metrics=metrics, groups=present, scenarios=scenarios,
        adapters={name: dict(CATALOG["adapters"][name], budgeted=name not in UNBUDGETED, transport=transport, codec=codec, topology=topology, versions=versions.get(name))
                  for name, (transport, codec, topology, _) in VOICE_ADAPTERS.items()},
        notes=[note for note in CATALOG["notes"]
               if set(note.get("groups", present)) & present.keys() and set(note.get("metrics", metrics)) & metrics.keys()],
        cells=cells)
