"""Voice AI adapter runner with isolated impairment and atomic publication."""

import argparse
import json
import os
import sys
import tempfile
from contextlib import ExitStack
from functools import partial
from itertools import product
from pathlib import Path

from grader.stamp import default_cache
from grader import perceptual
from grader.voice.recovery import unrecovered
from grader.voice import registry
from grader.voice.report import EPOCH
from ..batch import measure
from ..build import build
from ..common import ROOT, Diagnostic, diagnostic_flags, diagnostic_source_identity, selected_seeds, selectors, staged
from ..host import exclusive, sample, wait_for_quiet
from ..netns import UNSHARE, check_support, checked, mismatch
from ..stamped import voice_inputs
from ..supervisor import clean_env, ctimes, launch
from .bundle import index, verify_call, verify_seed
from .contract import merge_roles, read_json, verify_silence, verify_synthesis
from .impairment import write_impairment_report
from .inputs import role_inputs
from .presentation import present
from .matrix import (
    AEC, AEC_KEYS, POLICY, TTS_SPEED, VOICE_ROWS, VOICE_DEFAULT_LATENCY_MS,
    VOICE_DEFAULT_MIN_LATENCY_MS, VOICE_SEEDS, gated, latency_budget, min_latency_budget,
    scenario_policy, voice_matrix, voice_profiles,
)


def model_dir(*args, **kwargs):
    from grader.voice.model import model_dir as load_model_dir
    return load_model_dir(*args, **kwargs)


def capture(row, latency, source, work, *, policy, profile, min_latency=VOICE_DEFAULT_MIN_LATENCY_MS, keep_failed=False):
    program = row.executable
    if not program.is_file() or not os.access(program, os.X_OK):
        raise FileNotFoundError(program)
    runner_dir = Path(tempfile.mkdtemp(dir=work.parent))
    failed = False
    try:
        (runner_dir / "profile.toml").write_text(profile)
        # Short, private scratch paths keep Chromium and PulseAudio within the Unix socket limit.
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ExitStack() as stack:
            control = Path(tmp) / "control"
            control.mkdir()
            inputs = Path(tmp) / "inputs"
            audio, reply_ms = role_inputs(source, inputs, policy)
            environments = {}
            for role in audio:
                (work / role).mkdir()
                runtimes = ("bun",) if role == "agent" and row.directory == "moq-js" else ()
                environments[role] = stack.enter_context(clean_env(Path(tmp) / role, runtimes=runtimes))
            config = dict(executable=str(program), adapter=row.name, latency=latency, min_latency=min_latency,
                          work=str(work), control=str(control), audio=audio, environments=environments,
                          policy=policy, tts_speed=TTS_SPEED, epoch=POLICY["epoch"],
                          recovery_timeout_ms=POLICY.get("recovery_timeout_ms"))
            command = [*UNSHARE, "--mount-proc", sys.executable, "-m", "runner.voice.network"]
            before = ctimes(inputs)
            launch(command, source, runner_dir, POLICY["min_idle_pct"], sample, keep_failed=keep_failed,
                   config=config, relay=work / "agent/relay.log")
            if ctimes(inputs) != before:
                raise ValueError("adapter changed its staged Voice inputs")
    except BaseException:
        failed = True
        raise
    finally:
        # Restore the diagnostic and grader layout only after the endpoints have exited.
        try:
            runner_dir.rename(work / "evidence")
        except OSError:
            if not failed:
                raise
            import shutil
            shutil.rmtree(runner_dir, ignore_errors=True)
    for name in ("wire_bytes_series.jsonl", "backend.json"):
        path = work / "evidence" / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or symlinked Voice evidence {name}")
        path.rename(work / name)
    return reply_ms


@checked
def record(cell, seed, source: Path, work: Path, max_latency_ms: int,
           min_latency_ms: int = VOICE_DEFAULT_MIN_LATENCY_MS, *, keep_failed=False,
           diagnostic: bool = False):
    """Capture one call and verify everything but its scores."""
    row = VOICE_ROWS[cell.adapter]
    policy = scenario_policy(cell.profile)
    floor = min_latency_budget(policy, min_latency_ms)
    latency = latency_budget(policy, max_latency_ms)
    if floor > latency:
        raise ValueError(f"min_latency_ms ({floor}) must not exceed max_latency_ms ({latency})")
    reply_ms = capture(row, latency, source, work, policy=policy, profile=cell.profile_text(seed),
                       min_latency=floor, keep_failed=keep_failed)
    report = read_json(work / "backend.json", "Voice backend report")
    if report["backend"] != "linux-netem":
        raise mismatch("backend", "linux-netem", report.get("backend"), "unexpected Voice impairment backend")
    nonrecovery = unrecovered(report, {"agent": read_json(work / "agent/agent.json", "agent manifest")})
    metadata = merge_roles(work, report, nonrecovery=nonrecovery)
    if nonrecovery:
        verify_silence(work)
    else:
        verify_synthesis(work / "agent", transport=row.transport, reply_ms=reply_ms, speed=TTS_SPEED)
    metadata.update(scenario=cell.profile, scenario_kind=policy["kind"],
                    uplink_asset_id=POLICY["uplink_asset_id"], downlink_asset_id=POLICY["downlink_asset_id"])
    if policy["kind"] == "aec":
        locked = {key: AEC[key] for key in AEC_KEYS}
        if any(policy[key] != value for key, value in locked.items()):
            raise mismatch("aec", locked, policy, "wrong AEC metadata")
        metadata.update(locked)
    if policy["kind"] == "nat-rebind":
        observed = report.get("rebind_ms")
        if type(observed) not in (int, float) or observed < 0:
            raise mismatch("rebind_ms", "non-negative timestamp", observed, "missing observed NAT rebind timing")
        metadata.update(rebind_ms=observed, ip_rebind_ms=observed, rebind_window_ms=500)
    (work / "metadata.json").write_text(json.dumps(metadata))
    manifest, verified = verify_call(work, cell, seed, floor, latency, diagnostic=diagnostic)
    # The publisher also reads marked preview bundles. Live calls and resumes cannot be previews.
    if "synthetic" in manifest.raw:
        raise mismatch("synthetic", "absent", manifest.raw["synthetic"], "synthetic live observation")
    write_impairment_report(work / "impairment.report.json", verified)
    present(row, policy["kind"], manifest.raw, work, nonrecovery=nonrecovery)
    return manifest.versions


def accept(cell, seed, work: Path, destination: Path, **options):
    """Assemble and verify the complete call before issuing its receipt."""
    for name in ("profile.toml", "host.jsonl"):
        (work / "evidence" / name).rename(destination / name)
    for name in ("adapter.json", "backend.json",
                 "wire_bytes_series.jsonl", "impairment.report.json", "presentation.json"):
        (work / name).rename(destination / name)
    return verify_seed(destination, cell, seed, **options).hashes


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

    options = dict(min_latency_ms=min_latency_ms, max_latency_ms=max_latency_ms,
                   diagnostic=diagnostic is not None)
    versions = {}

    def pin(cell, pins):
        if versions.setdefault(cell.adapter, pins) != pins:
            raise ValueError(f"changed versions for {cell.adapter}")

    def recheck(path, cell, seed):
        verified = verify_seed(path, cell, seed, **options)
        if "synthetic" in verified.manifest.raw:
            raise mismatch("synthetic", "absent", verified.manifest.raw["synthetic"], "synthetic live observation")
        return verified

    jobs = product(cells, selected_seeds(seeds, VOICE_SEEDS))
    with exclusive(), staged(output, diagnostic=diagnostic, resume=resume) as stage:
        if resume:
            jobs = list(diagnostic.pending(jobs, recheck,
                                           reused=lambda cell, call: pin(cell, call.manifest.versions)))
            if not jobs:
                return
            cells = {cell for cell, _ in jobs}
        build(VOICE_ROWS[cell.adapter].executable for cell in cells)
        bundle = stage / "bundle"
        with voice_inputs(cache) as source:
            def captured(cell, seed, work):
                pins = record(cell, seed, source, work, max_latency_ms, min_latency_ms,
                              keep_failed=keep_failed, diagnostic=diagnostic is not None)
                pin(cell, pins)
                return source

            contention_reruns = []
            completed = measure(stage, jobs, lambda cell: gated(cell.profile), captured,
                                ROOT / "grader/voice/grade", (), partial(accept, **options), voice=True,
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
