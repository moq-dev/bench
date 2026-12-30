"""Portable reports for a suite's newest run, using the same evidence as the site."""

import json
import re
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import median

from grader.video import freeze, playout_end, playout_start
from grader.voice import registry
from grader.av import registry as av_registry
from grader.y4m import FPS

from . import run
from .store import encode

SITE = "https://bench.moq.dev"
DELAY, FREEZE, FRAMES = "video.latency_ms.p95", "video.freeze_pct", "video.frames_received_pct"
RATE, VMAF = run.BITRATE, "video.vmaf.mean"
TURN, REPLY, ADDED = "uplink.end_of_turn_ms", "downlink.speech_coverage_pct", "downlink.added_delay_ms"
DELIVERY = {DELAY: "Video p95 ms", FREEZE: "Frozen %", FRAMES: "Frames received %"}
QUALITY = {RATE: "Delivered kb/s", VMAF: "VMAF", run.OFFERED: "Offered kb/s", **DELIVERY}
CODEC = "codec.bits_per_second"
AV_SCALE = {RATE: .001, run.OFFERED: .001}
AV = QUALITY | {
    "audio.latency_ms.p95": "Audio p95 ms", "audio.audio_coverage_pct": "Audio received %",
    "audio.silence_pct": "Silence %", "audio.visqol_mos": "ViSQOL",
    "startup.time_to_first_frame_ms": "First frame ms", "startup.time_to_720p_ms": "First 720p ms",
    "startup.time_to_first_audio_ms": "First audio ms",
}


def layout(data):
    """List a run's columns. A Voice run carries its own, except one published before they did."""
    if data["suite"] == "av":
        return ([dict(key=key, label=label, scale=AV_SCALE.get(key, 1)) for key, label in AV.items()]
                if data["schema_version"] == 14 else
                [dict(key=column["key"], label=column["label"], scale=AV_SCALE.get(column["key"], column.get("scale", 1))) for column in av_registry.columns(data["schema_version"])])
    return data["columns"] if "columns" in data else registry.columns(data["schema_version"])


def labels(data, chart=None):
    """Name each column, or only those under one chart, whose first two are its axes."""
    def shown(column):
        found = column.get("chart", [])
        return chart is None or chart in ([found] if isinstance(found, str) else found)

    return {column["key"]: column["label"] for column in layout(data) if shown(column)}


def factors(data):
    """Say what to multiply each column by."""
    return {column["key"]: column.get("scale", 1) for column in layout(data)}


def number(value):
    if abs(value) >= 1000:
        return f"{value:.0f}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def metric(cell, key):
    if cell["status"] != "ok":
        return None
    if key == CODEC:
        return run.summarize([seed["codec"]["bits_per_second"] for seed in cell["seeds"].values()])
    return cell["summary"].get(key)


def spread(cell, key, scale):
    summary = metric(cell, key)
    if not summary:
        return "—"
    mid, low, high = (number(summary[name] * scale) for name in ("median", "min", "max"))
    return f"{mid} [{low}–{high}]"


def text(x, y, value, style="", anchor="start"):
    return f'<text x="{x:g}" y="{y:g}" class="{style}" text-anchor="{anchor}">{escape(str(value))}</text>'


def svg(data, title, subtitle, height, content, width=1120):
    stamp = f'{data["kind"].upper()}   /   {data["run_id"]}'
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
        f'<title>{escape(title)} · {escape(stamp)}</title>',
        """<style>
svg{color:#162942;color-scheme:light dark}.paper{fill:#fafbfd}
text{fill:currentColor;font:14px system-ui,sans-serif;font-variant-numeric:tabular-nums}
.marker{font-weight:700;paint-order:stroke;stroke:#fafbfd;stroke-width:3px}
.heading{font-size:23px;font-weight:700}.label{font-weight:600}.small{font-size:13px}
path{fill:none;stroke:currentColor;stroke-width:1.6}.grid{opacity:.16;stroke-width:1}
.range{opacity:.5;stroke-width:2.5}.seed{opacity:.55}.dot{fill:currentColor}
@media(prefers-color-scheme:dark){svg{color:#e4ebf7}.paper{fill:#101b2a}.marker{stroke:#101b2a}}
</style><rect width="100%" height="100%" class="paper"/>""",
        text(24, 36, title, "heading"), text(width - 24, 34, stamp, "label", "end"), text(24, 64, subtitle),
        *content, "</svg>\n"
    ]).encode()


def medoid(points):
    """Nearest observed seed to the coordinate medians in units of each axis's range."""
    axes = [(median(v), max(v) - min(v) or 1) for v in zip(*points.values())]
    return min(points, key=lambda s: (sum(abs(v - mid) / width for v, (mid, width) in zip(points[s], axes)), int(s)))


def scatter(data, title, groups, columns):
    """Label actual observations by row number. Keep missing seeds out of the numeric axes."""
    xkey, ykey = list(columns)[:2]
    units = factors(data)
    rows = []
    for adapter, paths in groups.items():
        for path in paths:
            cell = data["cells"][path]
            points = {seed: (value["metrics"][xkey], value["metrics"][ykey]) for seed, value in cell.get("seeds", {}).items()}
            rows.append((adapter, path, cell, points))
    content = []
    scales = []
    for axis, key in enumerate((xkey, ykey)):
        values = [pair[axis] for *_, points in rows for pair in points.values() if pair[axis] is not None]
        low = min([0, *values])
        high = max([100 if key in (VMAF, REPLY) else 0, *values]) or 1
        scales.append((low, high))
        for i in range(5):
            value = (low + (high - low) * i / 4) * units[key]
            if axis:
                y = 380 - i * 65
                content.extend([f'<path class="grid" d="M86 {y}H910"/>', text(75, y + 5, number(value), anchor="end")])
            else:
                x = 86 + i * 206
                content.extend([f'<path class="grid" d="M{x} 120V380"/>', text(x, 409, number(value), anchor="middle")])
    (xl, xh), (yl, yh) = scales
    x = lambda v: 86 + 824 * (v - xl) / (xh - xl)
    y = lambda v: 380 - 260 * (v - yl) / (yh - yl)
    lane = "Dropped ending" if xkey == TURN else "Outage"
    content.extend([text(86, 98, columns[ykey], "label"), text(498, 433, columns[xkey], "label", "middle"),
                    text(1010, 98, lane, "label", "middle"), '<path class="grid" d="M1010 120V380"/>'])
    table_left, table_width = 272, 968
    step = table_width / len(columns)
    for j, label in enumerate(["Stack / seed range", *columns.values()]):
        content.append(text(table_left + step * (j - .5), 469, label, "label", "middle") if j else text(24, 469, label, "label"))
    previous = {}
    labels = defaultdict(list)
    for i, (adapter, path, cell, points) in enumerate(rows, 1):
        name = adapter
        if xkey == TURN:
            budget = data["scenarios"][path.split("/")[1]]["budget_ms"]
            name += f" · {budget} ms" if data["adapters"][adapter]["budgeted"] else " · fixed"
        complete = {s: p for s, p in points.items() if None not in p}
        if len(complete) < len(points):
            name += " ×"
        content.append(text(24, 472 + 25 * i, f"{i}   {name}", "small"))
        for j, key in enumerate(columns):
            value = cell["status"] if j == 0 and not points else spread(cell, key, units[key])
            content.append(text(table_left + step * (j + .5), 472 + 25 * i, value, "small", "middle"))
        content.append(f'<g><title>{escape(path)}</title>')
        for seed, (vx, vy) in points.items():
            if vx is None or vy is None:
                cy = y(vy) if vy is not None else 380
                content.append(f'<path class="outage" d="M1005 {cy-5:.1f}l10 10m0 -10l-10 10"/>')
                labels[1010, round(cy)].append(i)
            else:
                content.append(f'<circle class="seed dot" cx="{x(vx):.1f}" cy="{y(vy):.1f}" r="3"/>')
        if complete:
            seed = medoid(complete)
            cx, cy = x(complete[seed][0]), y(complete[seed][1])
            xs, ys = zip(*complete.values())
            content.append(f'<path class="range" d="M{x(min(xs)):.1f} {cy:.1f}H{x(max(xs)):.1f}M{cx:.1f} {y(min(ys)):.1f}V{y(max(ys)):.1f}"/>')
            if adapter in previous:
                px, py = previous[adapter]
                content.append(f'<path class="seed" d="M{px:.1f} {py:.1f}L{cx:.1f} {cy:.1f}"/>')
            previous[adapter] = cx, cy
            content.append(f'<circle class="dot" data-medoid="{seed}" cx="{cx:.1f}" cy="{cy:.1f}" r="5"/>')
            labels[round(cx), round(cy)].append(i)
        else:
            previous.pop(adapter, None)
        content.append("</g>")
    # Move close labels into separate rows and draw a leader back to each observation.
    taken = []
    for (cx, cy), indices in labels.items():
        label = ",".join(map(str, dict.fromkeys(indices)))
        width = 9 * len(label)
        left = min(cx + 9, 1096 - width)
        pos = min((v for v in range(116, 392, 17)
                   if abs(v - cy - 4) >= 12 and all(abs(v - b) >= 17 or left > r or left + width < l for l, r, b in taken)),
                  key=lambda v: abs(v - cy + 4), default=cy)
        taken.append((left, left + width, pos))
        content.extend([f'<path class="seed" d="M{cx} {cy}L{left} {pos-4}"/>', text(left, pos, label, "marker")])
    return svg(data, title, "Dots show seeds. Large dots mark medoids. Bars span paired seeds. Table shows median [min–max]. × marks missing coordinates.",
               496 + 25 * len(rows), content, width=1280)


def timeline(data, root, scenario, mode, groups, link):
    """Share one scored clock and delay scale across a strip for every stack."""
    traces = {}
    for adapter, (path,) in groups.items():
        cell = data["cells"][path]
        if cell["status"] != "ok":
            continue
        seeds = cell["seeds"]
        # Choose the actual median delay observation, with unavailable measurements last.
        ordered = sorted(seeds, key=lambda s: (seeds[s]["metrics"][DELAY] is None, seeds[s]["metrics"][DELAY] or 0, int(s)))
        seed = ordered[len(ordered) // 2]
        file = root / path / seed / "timeline.jsonl"
        if not file.is_file():
            continue
        with file.open() as stream:
            rows = [json.loads(line) for line in stream]
        traces[adapter] = seed, rows
    if not traces:
        return None
    duration = data["scenarios"][scenario]["duration_s"]
    warmup = data["warmup_s"]
    ends = {name: playout_end((duration + warmup) * FPS, rows) / 1000 - warmup
            for name, (_, rows) in traces.items()}
    stop = max(ends.values())
    delays = [r["latency_ms"] for _, rows in traces.values()
              for r in rows if r["fresh"] and r["latency_ms"] is not None and r["capture_ms"] >= 1000 * warmup]
    peak = max([1, *delays])
    x = lambda at: 226 + 858 * at / stop
    lane_height, delay_height = 94, 48
    lane_top = 220
    video_offset = delay_height + 18
    plot_bottom = lane_top + lane_height * len(traces)
    out = [text(24, 109, "Link capacity · Mb/s", "label"), text(24, 193, "Video delay · ms", "label"),
           text(226, 193, f"shared scale · 0–{number(peak)} ms", "small")]
    for i in range(6):
        at = duration * i / 5
        out += [f'<path class="grid" d="M{x(at):.1f} 92V{plot_bottom}"/>']
    rates = [(0, link["bits_per_second"]), *((s["at_s"], s["bits_per_second"]) for s in link["steps"])]
    maximum = max(rate for _, rate in rates)
    curve = ""
    for at, rate in rates:
        level = 158 - 43 * rate / maximum
        curve += f'H{x(at):.1f}V{level:.1f}' if curve else f'M226 {level:.1f}'
        out.append(text(x(at) + 5, level - 6, number(rate / 1e6)))
    out.append(f'<path class="capacity" d="{curve}H{x(duration):.1f}"/>')
    for i in range(3):
        out.append(text(210, lane_top + delay_height - delay_height * i / 2 + 5, number(peak * i / 2), anchor="end"))
    for i, (adapter, (seed, rows)) in enumerate(traces.items()):
        strip_top = lane_top + i * lane_height
        video_y = strip_top + video_offset
        end = ends[adapter]
        delay, sizes, holds = [], [], []
        start = playout_start(rows, warmup) / 1000 - warmup
        due = start
        previous = start - 1 / FPS
        for row in rows:
            at = row["capture_ms"] / 1000 - warmup
            if at > end:
                break
            if not sizes or sizes[-1][1] != row["height"]:
                sizes.append((max(at, 0), row["height"]))
            if row["fresh"]:
                late = at - due > 1e-6
                if late and freeze(previous * 1000, at * 1000, start * 1000):
                    holds.append((due, at))
                if at >= 0 and row["latency_ms"] is not None:
                    if not delay or late:
                        delay.append([])
                    delay[-1].append((x(at), strip_top + delay_height - delay_height * row["latency_ms"] / peak))
                previous = at
                due = max(start, at + 1 / FPS)
        if due < end and freeze(previous * 1000, end * 1000, start * 1000):
            holds.append((due, end))
        out += [f'<path class="grid" d="M226 {strip_top + delay_height:.1f}H1084"/>',
                f'<path class="grid" d="M226 {strip_top + delay_height / 2:.1f}H1084"/>',
                f'<path class="grid" d="M226 {strip_top:.1f}H1084"/>',
                text(24, strip_top + 13, adapter, "label"), text(90, strip_top + 30, f"seed {seed}", "small"),
                f'<g class="delay-strip" data-stack="{escape(adapter)}" data-y-max="{peak:g}"><title>{escape(adapter)} delay</title>']
        for segment in delay:
            # A moveto alone paints nothing. Show isolated updates without bridging the freeze.
            if len(segment) == 1:
                cx, cy = segment[0]
                out.append(f'<circle class="delay dot" cx="{cx:.1f}" cy="{cy:.1f}" r="2"/>')
            else:
                line = "M" + "L".join(f"{a:.1f} {b:.1f}" for a, b in segment)
                out.append(f'<path class="delay" d="{line}"/>')
        out.append("</g>")
        for (at, height), until in zip(sizes, [a for a, _ in sizes[1:]] + [end]):
            if until <= at:
                continue
            h = 18 * height / 720
            out.append(f'<rect fill="currentColor" opacity=".45" x="{x(at):.2f}" y="{video_y+5-h:.2f}" width="{x(until)-x(at):.2f}" height="{h:g}"><title>{height}p</title></rect>')
            if x(until) - x(at) >= 50:
                out.append(text(x(at) + 4, video_y + 1, f"{height}p", "small"))
        for a, b in holds:
            out.append(f'<path class="freeze" d="M{x(a):.2f} {video_y+12}H{x(b):.2f}" style="stroke-width:5"/>')
    for i in range(6):
        at = duration * i / 5
        out.append(text(x(at), plot_bottom + 25, f"{at:g} s", anchor="middle"))
    return svg(data, f"{scenario} · {mode}", "Median p95 delay seed per stack  /  seconds after warmup  /  each strip shares the delay scale  /  band height = resolution  /  underline = frozen picture",
               plot_bottom + 50, out)


def charts(data, root):
    by_test = defaultdict(dict)
    for path in data["cells"]:
        adapter, test = path.split("/", 1)
        by_test[test][adapter] = [path]
    if data["suite"] == "av":
        for test, groups in by_test.items():
            scenario, mode = test.rsplit("/", 1)
            title = f"{scenario} · {mode}"
            slug = f"{scenario.split('/')[-1]}-{mode}"
            yield f"{slug}-latency-freeze", scatter(data, title + " · delay and freeze", groups, DELIVERY)
            yield f"{slug}-bitrate-vmaf", scatter(data, title + " · bitrate and VMAF", groups, QUALITY)
            link = data["scenarios"][scenario]["links"][mode]["up" if mode == "sender" else "down"]
            if link["steps"] and (plot := timeline(data, root, scenario, mode, groups, link)):
                yield f"{slug}-timeline", plot
    else:
        sweeps, starts = defaultdict(lambda: defaultdict(list)), {}
        # Epoch 1 kept its sweep of max latencies in a group of its own.
        for name in data["groups"].get("budget", data["groups"]["dropout"])["scenarios"]:
            scenario = data["scenarios"][name]
            drop = scenario["blackout_ms"], scenario["start_ms"]
            found = {scenario["start_ms"] + offset for offset in scenario.get("seed_start_offsets_ms", [0])}
            starts[drop] = "–".join(str(at) for at in sorted({min(found), max(found)}))
            for adapter, paths in by_test.get(f"{name}/sender", {}).items():
                sweeps[drop][adapter].extend(paths)
        for (length, start), groups in sweeps.items():
            title = f"WER and end of turn · {length} ms dropout at {starts[length, start]} ms"
            yield f"budget-{length}-{start}", scatter(data, title, groups, labels(data, "caller"))
        # Draw the longest dropout at each place. How long it lasts depends on the epoch, and epochs 1 to 3 name no place.
        longest = {}
        for name in data["groups"].get("reply", {}).get("scenarios", ()):
            scenario = data["scenarios"][name]
            place = scenario.get("placement")
            longest[place] = max(longest.get(place, (0, "")), (scenario["blackout_ms"], name))
        for place, (gone, name) in longest.items():
            if not (groups := by_test.get(f"{name}/sender")):
                continue
            subject, chart, where = {
                None: ("TTFA", "answer", ""), "start": ("TTFA", "reply-start", "start-of-reply "), "mid": ("added delay", "reply-mid", "mid-reply "),
            }[place]
            columns = labels(data, chart)
            if place == "mid":
                # The delay goes across, as in every other chart.
                columns = {ADDED: columns[ADDED], **columns}
            yield name, scatter(data, f"Reply speech and {subject} · {gone / 1000:g} s {where}dropout", groups, columns)


def markdown(data, base, pins):
    suite = data["suite"]
    columns, units = labels(data), factors(data)
    media = "comparison.mp4" if suite == "av" else "conversation.wav"
    host = data["host"]
    lines = [f"# {suite.upper()} · {data['kind'].upper()} · {data['run_id']}", "",
             f"Epoch {data['epoch']} · schema {data['schema_version']} · [run.json]({base}/run.json)", "",
             f"Host {escape(host['cpu'])} · {escape(host['arch'])} · {host['cores']} cores · kernel {escape(host['kernel'])}", "", "## Components", ""]
    for adapter, versions in pins.items():
        components = ", ".join(f"{k} {escape(str(v))}" for k, v in (versions or {}).items())
        lines.append(f"- {adapter} — {components or 'unavailable'}")
    lines += ["", "## What differs between stacks", ""]
    for note in data["notes"]:
        scope = ", ".join(note.get("adapters", []))
        lines.append(f"- {scope + ' — ' if scope else ''}{note['about']}")
    lines += ["", "## Measurements", "", "Median [minimum–maximum] across seeds. A dash means a measurement is unavailable.",
              "Evidence links identify each seed.", "", "| Stack | Scenario / mode | " + " | ".join(columns.values()) + " | Evidence |",
              "|---|---|" + "---:|" * len(columns) + "---|"]
    for path, cell in data["cells"].items():
        adapter, test = path.split("/", 1)
        values = " | ".join(spread(cell, key, units[key]) for key in columns)
        links = " ".join(f"[{seed}]({base}/{path}/{seed}/{media})" for seed in cell.get("seeds", {}))
        lines.append(f"| {adapter} | {test} | {values} | {links or cell['status']} |")
    return ("\n".join(lines) + "\n").encode()


def build_report(data, root, prefix):
    """Use immutable URLs even when a reader opens the report through a latest alias."""
    if any(not seed.isdecimal() for cell in data["cells"].values() for seed in cell.get("seeds", {})):
        raise ValueError("invalid seed")
    if any(not re.fullmatch(r"[\w-]+(?:/[\w-]+)+", path) for path in data["cells"]):
        raise ValueError("invalid cell path")
    base = f"{SITE}/{prefix}"
    files = {f"charts/{name}.svg": body for name, body in charts(data, root)}
    pins = {name: adapter["versions"] for name, adapter in data["adapters"].items()}
    # Clean is common to all stacks. Include both A/V roles where measured.
    def stats(cell, key):
        values = metric(cell, key)
        return {name: values[name] for name in ("median", "min", "max")} if values else None

    headline = {path: {key: stats(cell, key) for key in labels(data)}
                if cell["status"] == "ok" else cell for path, cell in data["cells"].items() if "/clean/" in path}
    summary = {key: data[key] for key in ("suite", "kind", "run_id", "epoch", "schema_version", "commit", "host", "seeds")}
    summary.update(components=pins, notes=data["notes"], clean=headline, results=f"{base}/results.md", charts=[f"{base}/{key}" for key in files])
    files["summary.json"] = encode(summary)
    if len(files["summary.json"]) >= 20_000:
        raise ValueError("summary.json exceeds the static report size limit")
    files["results.md"] = markdown(data, base, pins)
    return files


def generate(data_dir: Path, out_dir: Path, suites):
    """Follow each suite pointer. Empty histories have no report."""
    for suite in suites:
        pointer = json.loads((data_dir / suite.LATEST).read_text())
        if not pointer["runs"]:
            continue
        entry = pointer["runs"][0]
        run.started_at(entry["run_id"])
        epoch, schema = entry["epoch"], entry["schema_version"]
        if suite.EPOCHS.get(epoch) != schema:
            raise ValueError(f"unknown epoch {epoch}, schema version {schema}")
        prefix = f"{suite.folder(epoch)}/{entry['run_id']}"
        if entry["run"] != f"{prefix}/run.json":
            raise ValueError("unexpected run location")
        root = data_dir / prefix
        data = json.loads((root / "run.json").read_text())
        if (data["suite"] != suite.SUITE or data["run_id"] != entry["run_id"] or data["kind"] != pointer["kind"]
                or (data["epoch"], data["schema_version"]) != (epoch, schema)):
            raise ValueError("run does not match latest pointer")
        if data["suite"] == "voice" and not registry.readable_epoch(epoch, data["kind"]):
            raise ValueError(f"Voice epoch {epoch} is staged, so select it with --epoch and never as a published run")
        for name, body in build_report(data, root, prefix).items():
            path = out_dir / Path(suite.LATEST).stem / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
