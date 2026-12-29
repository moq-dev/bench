"""The Voice metrics and epochs, read from `profiles/voice`. Nothing else lists them.

One process measures one epoch: the active one, or the staged one after `--epoch`, which every process it starts
inherits through the environment.
"""

import argparse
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
    return epochs, active, staged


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
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, VARIABLE: str(number)})
    add(parser)


def policy(epoch: Epoch = SELECTED) -> dict:
    """Read an epoch's locked policy."""
    found = tomllib.loads((ROOT / epoch.policy).read_text())
    if (found["epoch"], found["schema_version"]) != (epoch.number, epoch.schema_version):
        raise ValueError(f"{epoch.policy} is not epoch {epoch.number}, schema {epoch.schema_version}")
    return found


def _since(entries: dict, schema: int) -> dict:
    return {key: entry for key, entry in entries.items() if entry.get("since_schema", 1) <= schema}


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
    """List the static report's columns for a report schema."""
    return [dict(key=key, **{name: value for name, value in column.items() if name != "order"})
            for key, column in _ordered({**_since(METRICS, schema), **SCHEMA["observed"]}, "column")]


def quick(schema: int) -> tuple[tuple[str, str], ...]:
    """List the label and report key of each column of `just quick`."""
    return tuple((column["label"], key) for key, column in _ordered(_since(METRICS, schema), "quick"))


def validate(report: dict, schema: int) -> None:
    """Check every value that a report section declares against its type and bounds."""
    for key, entry in _since({**METRICS, **SCHEMA["fields"]}, schema).items():
        section, *path = key.split(".")
        value = report.get(section)
        if entry.get("derived") or not isinstance(value, dict):
            continue
        for name in path:
            # A distribution is null as a whole when nothing arrived.
            if value is None:
                break
            value = value.get(name, KeyError) if isinstance(value, dict) else KeyError
            if value is KeyError:
                break
        if value is KeyError:
            if entry.get("required"):
                raise ValueError(f"missing voice metric {key}")
        elif value is None:
            if not entry.get("nullable"):
                raise ValueError(f"voice metric {key} cannot be null")
        elif (type(value) not in TYPES[entry["type"]]
              or entry["type"] != "string" and not (math.isfinite(value) and entry.get("min", -math.inf) <= value <= entry.get("max", math.inf))):
            raise ValueError(f"invalid voice metric {key}")
