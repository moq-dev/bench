"""A deterministic, diagnostic-only inner loop for the highest-signal cells."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from grader.voice import registry
from grader import perceptual
from grader.av import registry as av_registry

from . import __main__ as av_runner
from .matrix import MOQ_REV, ROWS
from .voice import run as voice_runner
from .voice.matrix import VOICE_ROWS
from .netns import check_support
from .host import exclusive


AV_DEFAULT = "moq-native-direct"
AV_BASELINE = "webrtc-chrome-p2p"
AV_SCENARIOS = ("clean", "cellular-step", "av-bloat")
VOICE_DEFAULT = "moq-js-direct"
VOICE_BASELINE = "webrtc-chrome-tuned"
def _profile(policy, kind, placement="mid"):
    candidates = [(name, scenario) for name, scenario in policy["scenarios"].items()
                  if scenario.get("kind") == kind and (placement is None or scenario.get("placement") == placement)]
    if not candidates:
        candidates = [(name, scenario) for name, scenario in policy["scenarios"].items()
                      if scenario.get("kind") == kind]
    if not candidates:
        raise ValueError(f"Voice policy has no {kind} scenario")
    return max(candidates, key=lambda item: item[1].get("blackout_ms", 0))[0]


def voice_profiles():
    policy = registry.policy()
    return ("clean", _profile(policy, "uplink-blackout"), _profile(policy, "downlink-blackout"), "nat-rebind")


VOICE_PROFILES = voice_profiles()

AV_METRICS = av_registry.quick()
VOICE_METRICS = registry.quick(registry.SELECTED.schema_version)


@dataclass(frozen=True)
class QuickPlan:
    """The exact diagnostic cells selected by the command line."""

    av: tuple[str, ...]
    voice: tuple[str, ...]


def _kinds(adapter: str) -> tuple[str, ...]:
    kinds = tuple(kind for kind, rows in (("av", ROWS), ("voice", VOICE_ROWS)) if adapter in rows)
    if kinds:
        return kinds
    raise ValueError(f"unknown adapter: {adapter}")


def select_plan(suite: str = "all", adapters: Iterable[str] = (), baseline: bool = False) -> QuickPlan:
    """Resolve suite, adapter and baseline flags without touching the network."""
    explicit = tuple(dict.fromkeys(adapters))
    for adapter in explicit:
        _kinds(adapter)
    if suite not in {"av", "voice", "all"}:
        raise ValueError(f"unknown suite: {suite}")
    selected = {"av": [], "voice": []}
    if explicit:
        for adapter in explicit:
            kinds = _kinds(adapter)
            if suite != "all" and suite not in kinds:
                raise ValueError(f"--adapter {adapter} does not belong to --suite {suite}")
            for kind in kinds if suite == "all" else (suite,):
                selected[kind].append(adapter)
    else:
        if suite in ("av", "all"):
            selected["av"].append(AV_DEFAULT)
        if suite in ("voice", "all"):
            selected["voice"].append(VOICE_DEFAULT)
    for kind, name in (("av", AV_BASELINE), ("voice", VOICE_BASELINE)):
        if baseline and selected[kind] and name not in selected[kind]:
            selected[kind].append(name)
    if not selected["av"] and not selected["voice"]:
        raise ValueError("no adapters selected")
    return QuickPlan(tuple(selected["av"]), tuple(selected["voice"]))


def _check_native_override(adapters: Iterable[str]) -> None:
    """Prevent a standalone Voice native crate from silently comparing itself."""
    active = os.environ.get("BENCH_MOQ_REVISION", MOQ_REV)
    if active != MOQ_REV and any(adapter in {"moq-native-direct", "moq-native-relay"} for adapter in adapters):
        raise ValueError(
            "Voice moq-native adapters require BENCH_MOQ_REVISION to match flake.lock "
            f"({MOQ_REV}), got {active!r}. Use moq-js-direct until retire-voice-moq-native-crate lands."
        )


def _value(data: dict, path: str):
    value = data
    for field in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(field)
    return value


def _number(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return f"{value:.2f}" if isinstance(value, float) else str(value)


def _delta(new, old):
    if type(new) in (int, float) and type(old) in (int, float):
        return new - old
    return None


def collect_metrics(root: Path, plan: QuickPlan | None = None) -> dict[tuple[str, str, str], dict[str, object]]:
    """Read one-seed reports from a quick output tree without trusting indexes."""
    rows: dict[tuple[str, str, str], dict[str, object]] = {}
    if not root.is_dir():
        return rows
    report_paths = [path for suite in ("av", "voice")
                    for path in (root / suite).rglob("report.json") if (root / suite).is_dir()]
    for report_path in sorted(report_paths):
        if report_path.parent.name != "1":
            continue
        report = json.loads(report_path.read_text())
        relative = report_path.relative_to(root).parts
        if report.get("suite") == "voice":
            if len(relative) < 5:
                raise ValueError(f"invalid Voice quick report path: {report_path}")
            adapter, profile, mode = relative[-5], relative[-4], relative[-3]
            metrics = {label: _value(report, path) for label, path in VOICE_METRICS}
            key = ("voice", adapter, profile)
        else:
            if len(relative) < 6:
                raise ValueError(f"invalid A/V quick report path: {report_path}")
            adapter, scenario, mode = relative[-6], relative[-4], relative[-3]
            metrics = {label: _value(report, path) for label, path in AV_METRICS}
            key = ("av", adapter, f"{scenario}/{mode}")
        if plan is not None:
            allowed = ((key[0] == "av" and key[1] in plan.av and key[2].split("/", 1)[0] in AV_SCENARIOS)
                       or (key[0] == "voice" and key[1] in plan.voice and key[2] in VOICE_PROFILES))
            if not allowed:
                continue
        if key[0] == "voice" and "epoch" in report and report["epoch"] != registry.SELECTED.number:
            raise ValueError(f"Voice quick report {report_path} belongs to epoch {report['epoch']}, expected {registry.SELECTED.number}")
        if key in rows:
            raise ValueError(f"duplicate quick report for {key}")
        rows[key] = metrics
    return rows


def _summary(root: Path, compare: Path | None, plan: QuickPlan | None):
    """Generate the terminal and JSON views from the same seed-1 reports."""
    current = collect_metrics(root, plan)
    if compare is not None and not compare.is_dir():
        raise FileNotFoundError(compare)
    previous = collect_metrics(compare, plan) if compare is not None else {}
    result = {"av": {}, "voice": {}}
    lines = ["Quick diagnostic summary", ""]
    comparisons = []
    for kind, title, metric_set in (("av", "A/V", AV_METRICS), ("voice", "Voice", VOICE_METRICS)):
        keys = [key for key in sorted(current.keys() | previous.keys()) if key[0] == kind]
        if any(key in current for key in keys):
            lines.append(title)
            lines.append(" | ".join(("adapter", "scenario", *(label for label, _ in metric_set))))
        for key in keys:
            _, adapter, scenario = key
            now, old = current.get(key, {}), previous.get(key, {})
            metrics = {}
            for label, _ in metric_set:
                new, prior = now.get(label), old.get(label)
                metrics[label] = dict(old=prior, new=new, delta=_delta(new, prior))
            result[kind].setdefault(adapter, {})[scenario] = metrics
            if key in current:
                lines.append(" | ".join((adapter, scenario, *(_number(now[label]) for label in metrics))))
            if compare is not None:
                detail = "missing paired row"
                if key in current and key in previous:
                    detail = ", ".join(
                        f"{label}={_number(pair['old'])}->{_number(pair['new'])} (delta {_number(pair['delta'])})"
                        for label, pair in metrics.items())
                comparisons.append(f"{kind} {adapter} {scenario} | {detail}")
        if keys:
            lines.append("")
    if compare is not None:
        lines.extend((f"Comparison to {compare}", "", *comparisons, ""))
    return "\n".join(lines), result


def render_summary(root: Path, compare: Path | None = None, plan: QuickPlan | None = None) -> str:
    """Render paired objective metrics and optional deltas from an earlier run."""
    return _summary(root, compare, plan)[0]


def run_quick(output: Path, *, suite: str = "all", adapters: Iterable[str] = (), baseline: bool = False,
              resume: bool = False, keep_failed: bool = False, compare: Path | None = None,
              cache: Path | None = None) -> str:
    """Run seed 1 for the selected cells, then return the terminal summary."""
    plan = select_plan(suite, adapters, baseline)
    _check_native_override(plan.voice)
    output = output.absolute()
    if compare is not None and not compare.is_dir():
        raise FileNotFoundError(compare)
    if plan.av:
        options = dict(adapter=plan.av, scenario=AV_SCENARIOS, seeds=(1,), keep_failed=keep_failed, resume=resume)
        if cache is not None:
            options["cache"] = cache
        av_runner.run(output / "av", **options)
    if plan.voice:
        options = dict(adapter=plan.voice, profile=VOICE_PROFILES, seeds=(1,), keep_failed=keep_failed, resume=resume)
        if cache is not None:
            options["cache"] = cache
        voice_runner.run_voice(output / "voice", **options)
    summary, result = _summary(output, compare, plan)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        path = Path(tmp) / "quick.json"
        path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        path.replace(output / "quick.json")
    print(summary, end="" if summary.endswith("\n") else "\n")
    return summary


def main() -> None:
    suite_parser = argparse.ArgumentParser(add_help=False)
    suite_parser.add_argument("--suite", choices=("av", "voice", "all"), default="all")
    suite = suite_parser.parse_known_args()[0].suite
    parser = argparse.ArgumentParser(description=__doc__)
    # A/V and Voice keep independent epoch numbers.  Select the registry for the
    # requested suite before adding --epoch so staged rehearsals reach the right
    # runner.  The all-suite command retains the historical Voice --epoch flag.
    (av_registry if suite == "av" else registry).choose(parser)
    parser.add_argument("output", nargs="?", type=Path, default=Path(".tmp/quick"))
    parser.add_argument("--suite", choices=("av", "voice", "all"), default="all")
    parser.add_argument("--baseline", action="store_true", help="include the paired Chrome baseline")
    parser.add_argument("--adapter", action="append", choices=tuple(dict.fromkeys((*ROWS, *VOICE_ROWS))))
    parser.add_argument("--compare", type=Path, help="show deltas against another quick output")
    parser.add_argument("--cache", type=Path, help="cache for stamped media, models and perceptual assets")
    parser.add_argument("--resume", action="store_true", help="reuse accepted seed-1 evidence")
    parser.add_argument("--keep-failed", action="store_true", help="retain failed captures")
    args = parser.parse_args()
    plan = select_plan(args.suite, args.adapter or (), args.baseline)
    _check_native_override(plan.voice)
    check_support()
    if args.cache is not None:
        args.cache = args.cache.expanduser()
    with exclusive():
        if plan.voice:
            voice_runner.model_dir(args.cache)
        perceptual.prefetch(args.cache)
    del args.epoch
    run_quick(output=args.output, suite=args.suite, adapters=args.adapter or (), baseline=args.baseline,
              resume=args.resume, keep_failed=args.keep_failed, compare=args.compare, cache=args.cache)


if __name__ == "__main__":
    main()
