"""The Voice metrics and epochs, read from `profiles/voice`. Nothing else lists them.

One process measures one epoch: the active one, or the staged one after `--epoch`, which every process it starts
inherits through the environment.
"""

import argparse
import functools
import math
import os
import sys
import tomllib
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "profiles" / "voice"
VARIABLE = "BENCH_VOICE_EPOCH"
# What run.json says about a metric. The rest of its entry is for the harness.
SHOWN = ("label", "unit", "better", "objective", "scale", "about", "short", "with")
CHECKED = {"type", "min", "max", "nullable", "required", "since_schema"}
KNOWN = {*SHOWN, *CHECKED, "table", "kinds", "not", "derived", "column", "quick"}
TYPES = {"number": (int, float), "integer": (int,), "string": (str,)}


class Epoch(NamedTuple):
    number: int
    first_schema: int
    schema_version: int
    policy: str
    # False for an epoch retired before any run was published, which leaves its folder unlocked.
    published: bool = True


def _epochs(data: dict) -> tuple[dict[int, Epoch], int, int | None]:
    """Check the list of epochs. Return them with the active one and any staged one."""
    if extra := data.keys() - {"active", "staged", "epochs"}:
        raise ValueError(f"unknown Voice epoch settings {sorted(extra)}")
    epochs = {int(number): Epoch(int(number), **epoch) for number, epoch in data["epochs"].items()}
    if any(not 1 <= epoch.first_schema <= epoch.schema_version for epoch in epochs.values()):
        raise ValueError("a Voice epoch's schemas run backwards")
    active, staged = data["active"], data.get("staged")
    if active not in epochs or staged is not None and (staged not in epochs or staged <= active):
        raise ValueError("the active and staged Voice epochs must be listed, the staged one last")
    if any(type(epoch.published) is not bool for epoch in epochs.values()) or not epochs[active].published:
        raise ValueError("only a retired Voice epoch can be marked unpublished")
    return epochs, active, staged


def applies(metric: dict, kind: str) -> bool:
    """Say whether a kind of scenario is scored on a metric."""
    return kind in metric.get("kinds", [kind]) and kind not in metric.get("not", [])


def _charts(column: dict) -> list[str]:
    """List the charts that also show a column."""
    chart = column.get("chart", [])
    return [chart] if isinstance(chart, str) else chart


def _shown_since(metric: dict, place: str) -> int:
    """The first schema that shows a metric in a place, which may be later than the metric itself."""
    return max(metric.get("since_schema", 1), metric[place].get("since_schema", 1))


def _check_pairs(metrics: dict) -> None:
    """Never let a score be shown without the ones it has to be read with, at any schema that has both."""
    # Every kind that an entry names, and one that none does.
    kinds = {"", *(kind for metric in metrics.values() for name in ("kinds", "not") for kind in metric.get(name, ()))}
    for key, metric in metrics.items():
        for other in metric.get("with", ()):
            pair = metrics[other]
            if any(applies(metric, kind) and not applies(pair, kind) for kind in kinds):
                raise ValueError(f"Voice metric {key} is scored in scenarios without its pair {other}")
            for place in ("column", "quick"):
                if place not in metric:
                    continue
                if place not in pair:
                    raise ValueError(f"Voice metric {key} has a {place} setting and its pair {other} has none")
                if _shown_since(pair, place) > max(_shown_since(metric, place), pair.get("since_schema", 1)):
                    raise ValueError(f"Voice metric {key} has a {place} setting before its pair {other}")
            for chart in _charts(metric.get("column", {})):
                if chart not in _charts(pair["column"]):
                    raise ValueError(f"Voice metric {key} is in the {chart} chart without its pair {other}")


def _schema(data: dict) -> dict:
    """Reject an entry that a consumer would misread or silently skip."""
    metrics, tables = data["metrics"], [table["id"] for table in data["tables"]]
    for key, metric in metrics.items():
        if extra := metric.keys() - KNOWN:
            raise ValueError(f"unknown settings for Voice metric {key}: {sorted(extra)}")
        if missing := {"label", "about", "unit", "better", "table"} - metric.keys():
            raise ValueError(f"Voice metric {key} has no {sorted(missing)}")
        if metric["table"] not in tables or metric["better"] not in ("lower", "higher", "none"):
            raise ValueError(f"Voice metric {key} has an unknown table or direction")
        if unknown := set(metric.get("with", ())) - metrics.keys():
            raise ValueError(f"Voice metric {key} is paired with unknown {sorted(unknown)}")
        if metric.get("derived", False) == ("type" in metric):
            raise ValueError(f"Voice metric {key} needs a type, or to be derived")
    _check_pairs(metrics)
    used = {chart for metric in metrics.values() for chart in _charts(metric.get("column", {}))}
    if unknown := data.get("charts", {}).keys() - used:
        raise ValueError(f"no Voice metric is in the charts {sorted(unknown)}")
    for key, field in data["fields"].items():
        if key in metrics or "type" not in field or field.keys() - CHECKED - {"unshown"}:
            raise ValueError(f"invalid Voice report field {key}")
    for key, entry in {**metrics, **data["fields"]}.items():
        if entry.get("type", "number") not in TYPES:
            raise ValueError(f"unknown type for {key}")
    return data


EPOCHS, ACTIVE, STAGED = _epochs(tomllib.loads((FOLDER / "epochs.toml").read_text()))
SELECTABLE = tuple(number for number in (ACTIVE, STAGED) if number is not None)
SCHEMA = _schema(tomllib.loads((FOLDER / "schema.toml").read_text()))
METRICS = SCHEMA["metrics"]
# Report keys that are neither scores nor worth a label.
UNSHOWN = {key for key, field in SCHEMA["fields"].items() if field.get("unshown")}


def _selected() -> Epoch:
    text = os.environ.get(VARIABLE, str(ACTIVE))
    if text not in map(str, SELECTABLE):
        raise ValueError(f"{VARIABLE}={text!r} is not an active or staged Voice epoch")
    return EPOCHS[int(text)]


SELECTED = _selected()


def choose(parser: argparse.ArgumentParser) -> None:
    """Add `--epoch`, and restart this command in the epoch it names.

    Seeds, scenarios and other choices of the parser come from the epoch, so it has to be known before they are.
    """
    def add(target):
        target.add_argument("--epoch", type=int, choices=SELECTABLE, default=SELECTED.number,
                            help="measure the active epoch, or rehearse the staged one (default: %(default)s)")

    first = argparse.ArgumentParser(prog=parser.prog, add_help=False)
    add(first)
    number = first.parse_known_args()[0].epoch
    if number != SELECTED.number:
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, VARIABLE: str(number)})
    add(parser)


def policy(epoch: Epoch = SELECTED) -> dict:
    """Read an epoch's locked policy."""
    found = tomllib.loads((ROOT / epoch.policy).read_text())
    if (found["epoch"], found["schema_version"]) != (epoch.number, epoch.schema_version):
        raise ValueError(f"{epoch.policy} is not epoch {epoch.number}, schema {epoch.schema_version}")
    return found


@functools.cache
def _kinds(number: int) -> dict[str, str]:
    """Name the kind of each scenario in an epoch."""
    found = policy(EPOCHS[number])
    scenarios = found["scenarios"]
    kinds = {name: scenario["kind"] for name, scenario in scenarios.items()}
    for name, kind in tuple(kinds.items()):
        for budget in found.get("swept_max_latency_ms", ()):
            kinds[f"{name}-max-{budget}"] = kind
    return kinds


def kind_of(number: int, scenario: str | None) -> str | None:
    """Name the kind of an epoch's scenario, or None for one that it does not list."""
    return _kinds(number).get(scenario)


def _since(entries: dict, schema: int) -> dict:
    return {key: entry for key, entry in entries.items() if entry.get("since_schema", 1) <= schema}


def readable_epoch(number: int, kind: str) -> bool:
    """Whether to show an epoch's run: a staged one only once this process selects it, and never as published.

    `readableEpoch` in `site/src/lib/voice/registry.ts` is the same rule.
    """
    return number in EPOCHS and (number != STAGED or SELECTED.number == STAGED and kind != "published")


def metrics(schema: int) -> dict[str, dict]:
    """List the metrics of a report schema in reading order, each paired only with others it has."""
    found = _since(METRICS, schema)
    return {key: {**metric, "with": pairs} if (pairs := [other for other in metric.get("with", ()) if other in found]) else
            {name: value for name, value in metric.items() if name != "with"} for key, metric in found.items()}


def describe(metric: dict) -> dict:
    """Keep what run.json says about a metric."""
    return {name: metric[name] for name in SHOWN if name in metric}


def tables(keys) -> list[dict]:
    """Lay out these metrics in tables, leaving out an empty one."""
    found = [dict(label=table["label"], keys=[key for key, metric in METRICS.items() if metric["table"] == table["id"] and key in keys])
             for table in SCHEMA["tables"]]
    return [table for table in found if table["keys"]]


def _ordered(entries: dict, name: str) -> list[tuple[str, dict]]:
    """Sort by the order an entry asks for. One that asks for none goes last."""
    return sorted(((key, entry[name]) for key, entry in entries.items() if name in entry),
                  key=lambda item: item[1].get("order", math.inf))


def columns(schema: int) -> list[dict]:
    """List the static report's columns for a report schema, each with the charts that schema has."""
    found = []
    for key, column in _ordered({**_since(METRICS, schema), **SCHEMA["observed"]}, "column"):
        if column.get("since_schema", 1) > schema:
            continue
        column = {name: value for name, value in column.items() if name not in ("order", "since_schema")}
        charts = [chart for chart in _charts(column) if SCHEMA["charts"].get(chart, 1) <= schema]
        column.pop("chart", None)
        # One chart stays a bare name, as in the runs of earlier epochs.
        found.append(dict(key=key, **column, **(dict(chart=charts[0] if len(charts) == 1 else charts) if charts else {})))
    return found


def quick(schema: int) -> tuple[tuple[str, str], ...]:
    """List the label and report key of each column of `just quick`."""
    return tuple((column["label"], key) for key, column in _ordered(_since(METRICS, schema), "quick")
                 if column.get("since_schema", 1) <= schema)


def validate(report: dict, schema: int) -> None:
    """Check every value that a report section declares against its type and bounds.

    A scenario that its epoch does not list, such as a scorer's own test, has to have every required value.
    """
    kind = kind_of(report["epoch"], report.get("scenario"))
    for key, entry in _since({**METRICS, **SCHEMA["fields"]}, schema).items():
        section, *path = key.split(".")
        value = report.get(section)
        if entry.get("derived"):
            continue
        if value is None:
            continue
        if not isinstance(value, dict):
            raise ValueError(f"invalid voice metric {key}")
        for name in path:
            # A distribution is null as a whole when nothing arrived.
            if value is None:
                break
            if not isinstance(value, dict):
                raise ValueError(f"invalid voice metric {key}")
            value = value.get(name, KeyError)
            if value is KeyError:
                break
        if value is KeyError:
            if entry.get("required") and (kind is None or applies(entry, kind)):
                raise ValueError(f"missing voice metric {key}")
        elif value is None:
            if not entry.get("nullable"):
                raise ValueError(f"voice metric {key} cannot be null")
        elif (type(value) not in TYPES[entry["type"]]
              or entry["type"] != "string" and not (math.isfinite(value) and entry.get("min", -math.inf) <= value <= entry.get("max", math.inf))):
            raise ValueError(f"invalid voice metric {key}")
