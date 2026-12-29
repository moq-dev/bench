"""Voice AI adapter runner with isolated impairment and atomic publication."""

import argparse
import json
import os
import sys
from itertools import product
from pathlib import Path

from grader.audio import RATE, read_wav
from grader.stamp import VOICE_ROLES, default_cache
from grader import perceptual
from grader.voice import registry
from grader.voice.model import model_dir
from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from ..batch import measure
from ..build import build
from ..bundle import Diagnostic, diagnostic_flags, diagnostic_source_identity, selected_seeds, selectors, staged
from ..host import exclusive, sample, wait_for_quiet
from ..matrix import ROOT
from ..netns import UNSHARE, check_support, checked, mismatch
from ..stamped import voice_inputs
from ..supervisor import launch
from .bundle import clean, fingerprint, index
from .contract import merge_roles, rebound_ms, verify_adapter, verify_synthesis
from .impairment import verify_impairment, write_impairment_report
from .presentation import present
from .matrix import (
    AEC, AEC_KEYS, POLICY, TTS_SPEED, VOICE_ROWS, VOICE_DEFAULT_LATENCY_MS,
    VOICE_DEFAULT_MIN_LATENCY_MS, VOICE_SEEDS, latency_budget, min_latency_budget,
    scenario_policy, voice_matrix, voice_profiles,
)


def capture(row, latency, source, work, min_latency=VOICE_DEFAULT_MIN_LATENCY_MS, *, keep_failed=False):
    program = row.executable
    if not program.is_file() or not os.access(program, os.X_OK):
        raise FileNotFoundError(program)
    # A /proc of its own keeps Chromium's crash handler from hanging 5 s on PIDs it cannot find.
    command = [*UNSHARE, "--mount-proc", sys.executable, "-m", "runner.voice.network",
               program, row.name, str(latency), source, work, str(min_latency), str(POLICY["epoch"])]
    launch(command, source, work / "evidence", POLICY["min_idle_pct"], sample, keep_failed=keep_failed)


def _validate_role_assets(work: Path) -> None:
    """Require both endpoint roles to report the pinned corpus assets."""
    for role in ("caller", "agent"):
        metadata = json.loads((work / f"{role}.metadata.json").read_text())
        for key in ("uplink_asset_id", "downlink_asset_id"):
            if metadata.get(key) != POLICY[key]:
                raise mismatch(f"{role}.{key}", POLICY[key], metadata.get(key), "wrong Voice asset")


@checked
def record(cell, seed, source: Path, work: Path, max_latency_ms: int, reply_ms: float,
           min_latency_ms: int = VOICE_DEFAULT_MIN_LATENCY_MS, *, keep_failed=False,
           diagnostic: bool = False):
    """Capture one call and verify everything but its scores."""
    row = VOICE_ROWS[cell.adapter]
    policy = scenario_policy(cell.profile)
    floor = min_latency_budget(policy, min_latency_ms)
    latency = latency_budget(policy, max_latency_ms)
    if floor > latency:
        raise ValueError(f"min_latency_ms ({floor}) must not exceed max_latency_ms ({latency})")
    evidence = work / "evidence"
    evidence.mkdir()
    (evidence / "profile.toml").write_text(cell.profile_text(seed))
    capture(row, latency, source, work, min_latency=floor, keep_failed=keep_failed)
    backend = work / "backend.json"
    report = json.loads(backend.read_text())
    if report["backend"] != "linux-netem":
        raise mismatch("backend", "linux-netem", report.get("backend"), "unexpected Voice impairment backend")
    agent_observation = json.loads((work / "agent.json").read_text())
    nonrecovery = (POLICY["epoch"] >= 4 and policy["kind"] == "nat-rebind"
                   and report.get("rebinds") == 0
                   and agent_observation.get("encoded_bytes", {}).get("down") == 0)
    merge_roles(work, report["target"], allow_nonrecovery=nonrecovery, epoch=POLICY["epoch"],
                rebinds=report.get("rebinds", 0))
    _validate_role_assets(work)
    verify_synthesis(work, transport=row.transport, reply_ms=reply_ms, speed=TTS_SPEED, allow_empty=nonrecovery)
    metadata_path = work / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    if policy["kind"] == "aec":
        expected_aec = {key: AEC[key] for key in AEC_KEYS}
        if any(metadata.get(key) != value for key, value in expected_aec.items()):
            raise mismatch("aec", expected_aec, {key: metadata.get(key) for key in AEC_KEYS}, "wrong AEC metadata")
    if policy["kind"] == "nat-rebind":
        observed = report.get("rebind_ms")
        if type(observed) not in (int, float) or observed < 0:
            raise mismatch("rebind_ms", "non-negative timestamp", observed, "missing observed NAT rebind timing")
        # Adapter metadata is untrusted. The supervisor's measured
        # transition is the sole timestamp used by the grader.
        metadata.pop("rebind_ms", None)
        metadata.pop("ip_rebind_ms", None)
        metadata.update(rebind_ms=observed, ip_rebind_ms=observed, rebinds=report.get("rebinds", 0),
                        rebind_detected_ms=report.get("rebind_detected_ms"), rebind_outage=nonrecovery)
        metadata["rebind_window_ms"] = 500
    metadata.update(scenario=cell.profile, scenario_kind=policy["kind"])
    metadata_path.write_text(json.dumps(metadata))
    manifest, verified = verify_call(work, cell, seed, floor, latency,
                                     allow_nonrecovery=nonrecovery, diagnostic=diagnostic)
    write_impairment_report(work / "impairment.report.json", verified)
    present(row, policy["kind"], manifest.raw, work, allow_empty_downlink=nonrecovery)


def verify_call(path, cell, seed, floor, latency, *, allow_nonrecovery: bool = False,
                diagnostic: bool = False):
    policy = scenario_policy(cell.profile)
    if not allow_nonrecovery:
        metadata_path = Path(path) / "metadata.json"
        if metadata_path.is_file():
            allow_nonrecovery = json.loads(metadata_path.read_text()).get("rebind_outage", False)
    direction = policy["direction"]
    backend = path / "backend.json"
    report = json.loads(backend.read_text())
    rebind = policy["kind"] == "nat-rebind"
    manifest = verify_adapter(
        path / "adapter.json", VOICE_ROWS[cell.adapter], mode=cell.mode, max_latency_ms=latency, min_latency_ms=floor,
        expected_remote=report["endpoint"], expected_interface="veth-c",
        require_rebind=rebind, rebind_at_ms=rebound_ms(report) if rebind else None,
        rebinds=report.get("rebinds", 0),
        allow_nonrecovery=allow_nonrecovery and POLICY["epoch"] >= 4 and rebind and report.get("rebinds") == 0,
        epoch=POLICY["epoch"],
        diagnostic=diagnostic)
    verified = verify_impairment(
        backend, direction=direction, encoded_bytes=manifest.encoded_bytes[direction],
        profile=cell.profile, seed=seed, require_rebind=rebind,
        allow_nonrecovery=allow_nonrecovery,
        epoch=POLICY["epoch"],
        require_live_reply=policy["kind"] == "downlink-blackout")
    return manifest, verified


def check_report(cell, destination):
    report = json.loads((destination / "report.json").read_text())
    validate(report)
    if (report["epoch"], report["schema_version"], report.get("scenario")) != (EPOCH, SCHEMA_VERSION, cell.profile):
        raise ValueError("mismatched Voice epoch, schema or scenario")
    if scenario_policy(cell.profile)["kind"] == "downlink-blackout" and not isinstance(report.get("downlink"), dict):
        raise ValueError(f"{cell.profile} grading omitted downlink evidence")
    if cell.profile == "clean":
        clean(report)


def accept(cell, work: Path, destination: Path):
    """Gate a graded call, then move its evidence beside its scores."""
    check_report(cell, destination)
    for name in ("profile.toml", "host.jsonl"):
        (work / "evidence" / name).rename(destination / name)
    for name in ("adapter.json", "backend.json",
                 "wire_bytes_series.jsonl", "impairment.report.json", "presentation.json"):
        (work / name).rename(destination / name)
    return fingerprint(destination)


def run_voice(output: Path, *, adapter=None, profile=None,
              max_latency_ms: int = VOICE_DEFAULT_LATENCY_MS,
              min_latency_ms: int = VOICE_DEFAULT_MIN_LATENCY_MS,
              seeds=None, keep_failed=False, resume=False, cache: Path | None = None) -> None:
    """Run Clean first and atomically publish only a complete matrix."""
    output = output.absolute()
    adapters, profiles = selectors(adapter), selectors(profile)
    if cache is not None:
        os.environ["BENCH_CACHE_DIR"] = str(cache)
    cache = cache or default_cache()
    if min_latency_ms < 0 or max_latency_ms < 0:
        raise ValueError("Voice latency bounds must be non-negative")
    if min_latency_ms > max_latency_ms:
        raise ValueError("min_latency_ms must not exceed max_latency_ms")
    diagnostic = None
    if adapter is not None or profile is not None or seeds is not None or keep_failed or resume:
        diagnostic = Diagnostic(output, keep_failed, min_latency_ms, max_latency_ms, diagnostic_source_identity())
    elif max_latency_ms != VOICE_DEFAULT_LATENCY_MS or min_latency_ms != VOICE_DEFAULT_MIN_LATENCY_MS:
        raise ValueError("full Voice publication uses the epoch default latency bounds")
    if profiles is not None:
        for name in profiles:
            scenario_policy(name)
    cells = [cell for cell in voice_matrix() if adapters is None or cell.adapter in adapters]
    if profiles is not None:
        rows = {cell.adapter for cell in cells if cell.profile in profiles}
        cells = [cell for cell in cells if cell.adapter in rows and (cell.profile == "clean" or cell.profile in profiles)]
    if not cells:
        raise ValueError(f"no Voice cell for adapter={adapter} profile={profile}")

    def recheck(path, cell, seed):
        hashes = fingerprint(path)
        if (path / "profile.toml").read_text() != cell.profile_text(seed):
            raise ValueError("wrong diagnostic profile")
        policy = scenario_policy(cell.profile)
        _, verified = verify_call(path, cell, seed, min_latency_budget(policy, min_latency_ms),
                                  latency_budget(policy, max_latency_ms), diagnostic=True)
        if verified.as_dict() != json.loads((path / "impairment.report.json").read_text()):
            raise ValueError("wrong impairment verdict")
        check_report(cell, path)
        return hashes

    jobs = product(cells, selected_seeds(seeds, VOICE_SEEDS))
    with exclusive(), staged(output, diagnostic=diagnostic, resume=resume) as stage:
        if resume:
            jobs = list(diagnostic.pending(jobs, recheck))
            if not jobs:
                return
            cells = {cell for cell, _ in jobs}
        build(VOICE_ROWS[cell.adapter].executable for cell in cells)
        bundle = stage / "bundle"
        with voice_inputs(cache) as source:
            reply_ms = len(read_wav(source / VOICE_ROLES[POLICY["downlink_asset_id"]][1])) * 1000 / RATE

            def captured(cell, seed, work):
                record(cell, seed, source, work, max_latency_ms, reply_ms, min_latency_ms,
                       keep_failed=keep_failed, diagnostic=diagnostic is not None)
                return source

            contention_reruns = []
            completed = measure(stage, jobs, lambda cell: cell.profile == "clean", captured,
                                ROOT / "grader/voice/grade", (), accept, voice=True,
                                diagnostic=diagnostic, contention_reruns=contention_reruns,
                                settle=lambda: wait_for_quiet(POLICY["min_idle_pct"]))
        if not diagnostic:
            (bundle / "index.json").write_text(json.dumps(index(bundle, completed, contention_reruns), indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    registry.choose(parser)
    parser.add_argument("output", type=Path, nargs="?", default=Path(f"runs/voice-epoch-{EPOCH}/new-run"),
                        help="where the finished bundle goes (default: %(default)s)")
    parser.add_argument("--adapter", action="append", choices=tuple(VOICE_ROWS),
                        help="diagnostic only, repeatable")
    parser.add_argument("--profile", action="append", choices=voice_profiles(),
                        help="repeatable Voice profile selector")
    parser.add_argument("--min-latency-ms", type=int, default=VOICE_DEFAULT_MIN_LATENCY_MS)
    parser.add_argument("--max-latency-ms", type=int, default=VOICE_DEFAULT_LATENCY_MS)
    parser.add_argument("--cache", type=Path)
    diagnostic_flags(parser, VOICE_SEEDS)
    args = parser.parse_args()
    check_support()
    if args.cache is not None:
        args.cache = args.cache.expanduser()
    with exclusive():
        model_dir(args.cache)  # Unpack once, before parallel graders share it.
        perceptual.prefetch(args.cache, aec=args.profile is None or "aec" in args.profile)
    options = vars(args)
    del options["epoch"]
    run_voice(**options)
