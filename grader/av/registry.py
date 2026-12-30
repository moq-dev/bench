"""A/V scores, layouts and epoch selection. Child graders inherit the selected epoch."""

import math
import os
import tomllib
from pathlib import Path

from ..registry import choose_epoch, epochs, ordered

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "profiles/av"
VARIABLE = "BENCH_AV_EPOCH"
EPOCHS, ACTIVE, STAGED = epochs(tomllib.loads((FOLDER / "epochs.toml").read_text()))
SELECTABLE = tuple(number for number in (ACTIVE, STAGED) if number is not None)
selection = os.environ.get(VARIABLE, str(ACTIVE))
if selection not in map(str, SELECTABLE):
    raise ValueError(f"{VARIABLE}={selection!r} is not an active or staged A/V epoch")
SELECTED = EPOCHS[int(selection)]
for epoch in EPOCHS.values():
    if epoch.policy != f"profiles/epoch-{epoch.number}/policy.toml":
        raise ValueError(f"wrong A/V policy for epoch {epoch.number}")


def choose(parser):
    choose_epoch(parser, SELECTABLE, SELECTED, VARIABLE)


def policy(epoch=SELECTED):
    return tomllib.loads((ROOT / epoch.policy).read_text())


def readable_epoch(number, kind):
    return number in EPOCHS and (number != STAGED or SELECTED.number == STAGED and kind != "published")


SHOWN = {"label", "unit", "better", "objective", "scale", "about", "short", "with", "dynamic"}
SETTINGS = SHOWN | {"type", "min", "max", "nullable", "derived", "since_schema", "table", "order",
                    "report_order", "column", "quick"}
TYPES = {"number": (int, float), "integer": (int,)}
SCHEMA = tomllib.loads((FOLDER / "schema.toml").read_text())


def metrics(schema):
    """Only include entries present when this schema shipped. Check pairs on every surface."""
    for key, entry in SCHEMA["metrics"].items():
        if unknown := set(entry.get("with", ())) - SCHEMA["metrics"].keys():
            raise ValueError(f"A/V metric {key} is paired with unknown {sorted(unknown)}")
    found = {key: entry for key, entry in SCHEMA["metrics"].items() if entry.get("since_schema", 1) <= schema}
    tables = {table["id"] for table in SCHEMA["tables"]}
    for key, entry in found.items():
        if (entry.keys() - SETTINGS or not {"label", "unit", "about", "better", "table"} <= entry.keys()
                or entry["table"] not in tables or entry["better"] not in ("lower", "higher", "zero", "none")
                or (entry.get("type") not in TYPES) != entry.get("derived", False)):
            raise ValueError(f"invalid A/V metric {key}")
    for key, entry in tuple(found.items()):
        if "with" in entry:
            found[key] = {**entry, "with": [other for other in entry["with"] if other in found]}
    for key, entry in found.items():
        for other in entry.get("with", ()):
            pair = found.get(other)
            if pair.get("dynamic") and not entry.get("dynamic"):
                raise ValueError(f"A/V metric {key} needs {other}")
            # Quick reads only grader reports. Link rates and resources are computed at publication.
            if ("quick" in entry and entry["quick"].get("since_schema", 1) <= schema
                    and not pair.get("derived")
                    and ("quick" not in pair or pair["quick"].get("since_schema", 1) > schema)):
                raise ValueError(f"quick metric {key} needs {other}")
            if ("column" in entry and entry["column"].get("since_schema", 1) <= schema
                    and ("column" not in pair or pair["column"].get("since_schema", 1) > schema
                         or set(entry["column"].get("chart", ())) - set(pair["column"].get("chart", ())))):
                raise ValueError(f"report column {key} needs {other}")
    return found


METRICS = metrics(SELECTED.schema_version)
SCORES = {key: entry for key, entry in sorted(METRICS.items(), key=lambda item: item[1].get("report_order", math.inf))
          if not entry.get("derived")}


def describe(entry):
    return {name: value for name, value in entry.items() if name in SHOWN}


def tables():
    keys = sorted(METRICS, key=lambda key: METRICS[key].get("order", math.inf))
    return [dict(label=table["label"], keys=placed) for table in SCHEMA["tables"]
            if (placed := [key for key in keys if METRICS[key]["table"] == table["id"]])]


def columns(schema):
    return [dict(key=key, **{name: value for name, value in column.items() if name not in ("order", "since_schema")})
            for key, column in ordered(metrics(schema), "column")
            if column.get("since_schema", 1) <= schema]


def quick(schema=SELECTED.schema_version):
    return tuple((column["label"], key) for key, column in ordered(metrics(schema), "quick")
                 if column.get("since_schema", 1) <= schema)


def validate(report, dynamic):
    """Extract every applicable score, including null distributions during outages."""
    values = {}
    for key, entry in SCORES.items():
        section, *path = key.split(".")
        value = report.get(section)
        if not isinstance(value, dict):
            raise ValueError(f"invalid {section}")
        if entry.get("dynamic") and not dynamic:
            present = True
            for name in path:
                if not isinstance(value, dict) or name not in value:
                    present = False
                    break
                value = value[name]
            if present:
                raise ValueError(f"unexpected {key} on a stationary profile")
            continue
        for name in path:
            if value is None:
                break
            if not isinstance(value, dict) or name not in value:
                raise ValueError(f"missing {key}")
            value = value[name]
        if value is None:
            if not entry.get("nullable"):
                raise ValueError(f"invalid {key}")
        elif (type(value) not in TYPES[entry["type"]] or not math.isfinite(value)
              or not entry.get("min", -math.inf) <= value <= entry.get("max", math.inf)):
            raise ValueError(f"invalid {key}")
        values[key] = value
    return values
