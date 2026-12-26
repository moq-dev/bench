"""Compare the observations in two run.json files, using their embedded catalogs."""

from html import escape


def shift(old: dict | None, new: dict | None) -> str | None:
    """Closed seed ranges must be disjoint. A null summary means some seed was unmeasured."""
    if old is None or new is None:
        if old is not new:
            return "measured" if new is not None else "unmeasured"
    elif old["max"] < new["min"]:
        return "higher"
    elif new["max"] < old["min"]:
        return "lower"
    return None


def compare(old: dict, new: dict) -> dict:
    """Compare shared cells, treating unavailable cells and absent metrics as null summaries."""
    for key in ("suite", "epoch", "schema_version"):
        if old[key] != new[key]:
            raise ValueError(f"cannot compare runs with different {key}")
    result = dict(suite=new["suite"], epoch=new["epoch"], schema_version=new["schema_version"],
                  old_run=old["run_id"], new_run=new["run_id"], component_pin_changes=[], objective=[], neutral=[])

    for adapter in sorted(old["adapters"].keys() & new["adapters"].keys()):
        before, after = (run["adapters"][adapter]["versions"] for run in (old, new))
        if before is None or after is None:
            continue
        for component in sorted(before.keys() | after.keys()):
            if before.get(component) != after.get(component):
                result["component_pin_changes"].append(dict(adapter=adapter, component=component,
                                                            old=before.get(component), new=after.get(component)))

    for path in sorted(old["cells"].keys() & new["cells"].keys()):
        cells = old["cells"][path], new["cells"][path]
        left, right = (cell.get("summary", {}) if cell["status"] == "ok" else {} for cell in cells)
        for key in sorted(left.keys() | right.keys()):
            values = (left.get(key), right.get(key))
            direction = shift(*values)
            if not direction:
                continue
            metric = new["metrics"].get(key, old["metrics"].get(key, {}))
            pairs = [dict(metric=name, old=left.get(name), new=right.get(name)) for name in metric.get("with", [])]
            event = dict(cell=path, metric=key, old=values[0], new=values[1], change=direction, paired=pairs,
                         cell_status=dict(old=cells[0]["status"], new=cells[1]["status"]),
                         cell_reason=dict(old=cells[0].get("reason"), new=cells[1].get("reason")))
            if metric.get("objective") is True:
                if direction in ("higher", "lower"):
                    event["change"] = "improvement" if direction == metric["better"] else "regression"
                result["objective"].append(event)
            else:
                result["neutral"].append(event)
    return result


def code(text: str | None) -> str:
    """Keep observed component names and pins inside their Markdown table cells."""
    if text is None:
        return "—"
    safe = escape(text).replace("|", "&#124;").replace("`", "&#96;").replace("\r", "&#13;").replace("\n", "&#10;")
    return f"<code>{safe}</code>"


def span(value: dict | None) -> str:
    return "null" if value is None else f"[{value['min']}, {value['max']}]"


def markdown(result: dict) -> str:
    lines = [f"## {result['suite']} · epoch {result['epoch']} · schema {result['schema_version']}",
             "", f"{code(result['old_run'])} → {code(result['new_run'])}", "",
             "Only disjoint seed ranges and changes in measurement availability are listed. "
             "Paired metrics include overlapping ranges. A null means at least one seed had no measurement, or the cell was unavailable.",
             "",
             "With three seeds per run, about 1 in 10 unchanged continuous metrics will show disjoint ranges by chance. "
             "A shift is not proof of a change or its cause.",
             "", "### Component pin changes", ""]
    if result["component_pin_changes"]:
        lines += ["| Adapter | Component | Old | New |", "| --- | --- | --- | --- |"]
        for pin in result["component_pin_changes"]:
            lines.append("| " + " | ".join(code(pin[key]) for key in ("adapter", "component", "old", "new")) + " |")
    else:
        lines.append("No pin changes.")
    for key, title in (("objective", "Objective delivery completeness shifts"), ("neutral", "Neutral trade-off shifts")):
        lines += ["", f"### {title}", ""]
        if not result[key]:
            lines.append("No shifts.")
            continue
        lines += ["| Cell | Metric | Change | Old → new seed range | Paired ranges | Cell status / reason |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for event in result[key]:
            paired = "<br>".join(f"{p['metric']} {span(p['old'])} → {span(p['new'])}" for p in event["paired"])
            status = event.get("cell_status")
            reason = event.get("cell_reason")
            state = "—" if status is None else f"{status['old']} → {status['new']}"
            if reason and (reason["old"] or reason["new"]):
                state += f" ({code(reason['old'])} → {code(reason['new'])})"
            lines.append(f"| `{event['cell']}` | {event['metric']} | {event['change']} | "
                         f"{span(event['old'])} → {span(event['new'])} | {paired or '—'} | {state} |")
    return "\n".join(lines) + "\n"
