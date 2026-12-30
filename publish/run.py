"""Re-verify a bundle from its own evidence and describe it in one JSON file.

The runner writes index.json only after a full matrix passed. Nothing here trusts that alone:
every seed is checked again with the runner's own functions before a byte is uploaded.
"""

import json
import os
import platform
import re
import tomllib
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from grader.report import EPOCH, SCHEMA_VERSION
from grader.av import registry
from runner import host
from runner.bundle import METRICS, clean, fingerprint, index, metrics, regular, summarize
from runner.matrix import GROUPS, POLICY, ROWS, SCENARIO_PRESET, SEEDS, Cell, matrix, scenario_budget
from runner.netns import duration
from runner.transport import route_key, verify
from . import resources

FORMAT = 1
SUITE, LATEST = "av", "latest.json"
# The schema that each epoch's runs have.
EPOCHS = {epoch.number: epoch.schema_version for epoch in registry.EPOCHS.values()}
CATALOG = json.loads((Path(__file__).parent / "catalog.json").read_text())
CATALOG["metrics"] = {key: registry.describe(metric) for key, metric in registry.METRICS.items()}
BITRATE = "link.bitrate_bps"
OFFERED = "link.offered_bitrate_bps"
KEYS = [*(f"{section}.{path}" for section, paths in METRICS.items() for path in paths), BITRATE, OFFERED,
        *resources.keys("sender", "receiver")]
# Why a cell has no numbers. A published run has none of these.
GAPS = ("missing", "void", "failed")
# What a description of the machine that measured holds.
HOST = dict(cpu=str, arch=str, cores=int, kernel=str)
RUN_ID = re.compile(r"(\d{4}-\d\d-\d\dT\d{4}Z)-([0-9a-f]{7})")
MAX_CONTENTION_RETRIES = 2
CONTENTION_RERUN_KEYS = {"cell", "seed", "attempt", "reason", "timestamp_utc"}


def folder(epoch: int) -> str:
    """Name the folder that holds an epoch's runs."""
    return f"runs/{epoch}"


FOLDER = folder(EPOCH)


def validate_contention_reruns(value) -> list[dict]:
    """Validate the bounded host-contention void log before it reaches a run description."""
    if not isinstance(value, list) or len(value) > MAX_CONTENTION_RETRIES:
        raise ValueError(f"contention_reruns must be a list of at most {MAX_CONTENTION_RETRIES} records")
    for record in value:
        if not isinstance(record, dict) or set(record) != CONTENTION_RERUN_KEYS:
            raise ValueError("malformed contention_reruns record")
        if type(record["cell"]) is not str or not record["cell"]:
            raise ValueError("malformed contention_reruns cell")
        if type(record["seed"]) is not int or record["seed"] < 0:
            raise ValueError("malformed contention_reruns seed")
        if type(record["attempt"]) is not int or not 1 <= record["attempt"] <= MAX_CONTENTION_RETRIES:
            raise ValueError("malformed contention_reruns attempt")
        if type(record["reason"]) is not str or not record["reason"]:
            raise ValueError("malformed contention_reruns reason")
        timestamp = record["timestamp_utc"]
        if type(timestamp) is not str:
            raise ValueError("malformed contention_reruns timestamp_utc")
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("malformed contention_reruns timestamp_utc") from error
        if parsed.tzinfo is None or parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
            raise ValueError("malformed contention_reruns timestamp_utc")
    return value


def started_at(run_id: str) -> str:
    """Read the start time out of a run ID such as 2027-01-05T0312Z-adc5a46."""
    match = RUN_ID.fullmatch(run_id)
    if not match:
        raise ValueError(f"expected a run ID like 2027-01-05T0312Z-adc5a46, got {run_id!r}")
    return datetime.strptime(match[1], "%Y-%m-%dT%H%MZ").replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")


@contextmanager
def judging(cell, seed: int):
    """Refuse a seed whose evidence is wrong or malformed, naming it."""
    try:
        yield
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError(f"{cell.path}/{seed}: {error}") from error


def evidence(root: Path, path: Path, fingerprint, profile: str, *names: str, preview=False) -> tuple[dict[str, str], list]:
    """Hash exactly the evidence that ships, from a capture of this profile. Return the named files' JSON too."""
    hashes = fingerprint(path, root=root)
    extra = {file.name for file in path.iterdir()} - hashes.keys()
    if preview:
        extra.discard(".verified.json")
    if extra:
        raise ValueError(f"unexpected files: {sorted(extra)}")
    if (path / "profile.toml").read_text() != profile:
        raise ValueError("profile.toml is not this cell's profile")
    return hashes, [json.loads((path / name).read_text()) for name in names]


def capture(root: Path, cell: Cell, seed: int, *, preview=False) -> tuple[dict, dict]:
    """Check one seed's evidence again. Return its file hashes and what to say about it."""
    path = root / cell.path / str(seed)
    with judging(cell, seed):
        hashes, (manifest, impairment, presentation, report) = evidence(
            root, path, fingerprint, cell.profile(seed),
            "adapter.json", "impairment.report.json", "presentation.json", "report.json", preview=preview)
        host.verify_log(path / "host.jsonl", POLICY["min_idle_pct"])
        verdict = impairment.pop("verdict", None)
        # The runner compared origin_ms with timestamps.json, which is too large to publish.
        try:
            checked = verify(cell, seed, manifest, impairment, dict(origin_ms=impairment.get("origin_ms")), path / "wire_series.jsonl")
        except ValueError as error:
            if "wire series" in str(error):
                raise ValueError("impairment.report.json does not support its verdict") from error
            raise
        if verdict != checked:
            raise ValueError("impairment.report.json does not support its verdict")
        if (presentation.get("plane"), presentation.get("source")) != ("user", cell.presentation):
            raise ValueError("presentation.json names the wrong plane or source")
        values = metrics(report, cell.dynamic)
        if values["video.unreadable_frames"] > sum(report["video"]["resolution_histogram"].values()):
            raise ValueError("more unreadable_frames than scored presentations")
        if cell.scenario == "clean":
            clean(report, values)
        # The kernel counts every row alike. Each stack's own encoded_bytes means something else (README.md, Bitrate).
        values[BITRATE] = 8000 * verdict["scored_bytes"] / verdict["scored_ms"]
        values[OFFERED] = 8000 * verdict["offered_bytes"] / verdict["scored_ms"]
        start = impairment["origin_ms"] + 1000 * POLICY["warmup_s"]
        peer = "receiver" if cell.mode == "sender" else "sender"
        pids = impairment["pids"]
        values.update(resources.measure(path, {cell.mode: pids["impaired"], peer: pids["peer"]}, peer,
                                        manifest["peer"].get("server_pid"), (start, start + 1000 * POLICY["duration_s"][cell.scenario])))
    return hashes, dict(
        metrics=values, resolutions=report["video"]["resolution_histogram"],
        encoder=manifest["encoder"], decoder=manifest["decoder"],
        h264_profile=manifest["h264_profile"], audio_bitrate_bps=manifest["audio_bitrate_bps"],
        opus_mode=manifest["opus_mode"],
        hop=manifest[route_key(ROWS[cell.adapter])], presentation=presentation["source"],
        encoded_bytes=verdict["encoded_bytes"], impaired_bytes=verdict["impaired_bytes"],
        layers=layers(manifest), latency_budget=manifest.get("latency_budget"),
        cpu_limited_pct=manifest["cpu_limited_pct"] if ROWS[cell.adapter].transport == "webrtc-udp" else None,
        versions=manifest["versions"], synthetic="synthetic" in manifest)


def layers(manifest: dict) -> list[dict] | None:
    """Put SFU simulcast and relay ladder observations in one shape, lowest first."""
    if "simulcast" in manifest:
        order = [entry["rid"] for entry in manifest["simulcast"]["encodings"]]
        found = sorted(manifest["simulcast"]["layers"], key=lambda layer: order.index(layer["rid"]))
        return [dict(name=layer["rid"], width=layer.get("frame_width"), height=layer.get("frame_height"),
                     frames_sent=layer["frames_sent"], bytes_sent=layer["bytes_sent"]) for layer in found]
    if "ladder" in manifest:
        sent = {entry["name"]: entry for entry in manifest["ladder"]["active_renditions"]}
        return [dict(name=entry["name"], width=entry["width"], height=entry["height"],
                     frames_sent=sent.get(entry["name"], {}).get("frames_sent", 0),
                     bytes_sent=sent.get(entry["name"], {}).get("bytes_sent", 0))
                for entry in manifest["ladder"]["catalog_renditions"]]
    return None


def check(root: Path) -> tuple[dict[Cell, dict[int, dict]], dict[str, str]]:
    """Accept only a complete, passing matrix. Return every capture and every file's hash."""
    return complete(root, matrix(), SEEDS, capture, index)


def complete(root: Path, cells, seeds, capture, index) -> tuple[dict, dict[str, str]]:
    """Require every seed of every cell to pass, and nothing else to be in the bundle. Works for any suite."""
    if root.is_symlink():
        raise ValueError("refusing a symlinked bundle")
    if not root.is_dir() or not regular(root / "index.json"):
        raise ValueError(f"{root} has no index.json, so the runner did not finish the full matrix")
    # Inspect even unexpected directories before reading any of the supplied files.
    base = root.resolve()
    found, pending = set(), [root]
    while pending:
        for entry in pending.pop().iterdir():
            if entry.is_symlink() or not entry.resolve().is_relative_to(base):
                raise ValueError(f"unsafe bundle path: {entry}")
            if entry.is_dir():
                pending.append(entry)
            elif regular(entry):
                found.add(str(entry.relative_to(root)))
            else:
                raise ValueError(f"expected a regular file without links: {entry}")
    completed, captures, files = {}, {}, {}
    for cell in cells:
        captures[cell] = {}
        for seed in seeds:
            completed[cell, seed], captures[cell][seed] = capture(root, cell, seed)
            files.update({f"{cell.path}/{seed}/{name}": value for name, value in completed[cell, seed].items()})
    extra = found - files.keys() - {"index.json"}
    if extra:
        raise ValueError(f"unexpected files in the bundle: {sorted(extra)[:5]}")
    # Recompute the summaries, since index.json is the only file no hash covers.
    index_data = json.loads((root / "index.json").read_text())
    if not isinstance(index_data, dict):
        raise ValueError("index.json must be an object")
    contention_reruns = validate_contention_reruns(index_data.get("contention_reruns"))
    expected = json.loads(json.dumps(index(root, completed, contention_reruns)))
    if json.loads((root / "index.json").read_text()) != expected:
        raise ValueError("index.json does not match the evidence")
    return captures, files


def link(config: dict) -> dict:
    """Spell out one direction of a profile in plain units."""
    rate = config.get("rate")
    return dict(
        delay_ms=duration(config.get("delay", "0ms")) * 1000, jitter_ms=duration(config.get("jitter", "0ms")) * 1000,
        loss_pct=round(100 * config.get("loss", 0), 6),
        bits_per_second=rate and rate["bits_per_second"], queue_ms=rate and duration(rate["queue"]) * 1000,
        batch=config.get("batch"),
        steps=[dict(at_s=duration(step["at"]), bits_per_second=step["bits_per_second"]) for step in config.get("steps", ())])


def scenario(group: str, name: str) -> dict:
    """Describe the link each way, for each end the impaired client can hold."""
    links = {}
    for mode in ("sender", "receiver"):
        profile = Cell(next(iter(ROWS)), group, name, mode).profile_data(SEEDS[0])
        links[mode] = {way: link(profile.get(way, {})) for way in ("up", "down")}
    min_ms, max_ms = scenario_budget(name)
    dynamic = bool(links["sender"]["up"]["steps"])
    scored = [key for key, metric in CATALOG["metrics"].items() if dynamic or not metric.get("dynamic")]
    return dict(CATALOG["scenarios"][f"{group}/{name}"], duration_s=POLICY["duration_s"][name],
                metrics=scored, preset=SCENARIO_PRESET.get(name), min_latency_ms=min_ms, max_latency_ms=max_ms, links=links)


def machine() -> dict:
    """Describe this host. The answer stays the same when asked again."""
    cpus = re.findall(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M)
    return dict(cpu=cpus[0] if cpus else platform.machine(), arch=platform.machine(), cores=os.cpu_count(),
                kernel=platform.release().split("-")[0])


def handed_over(text: str) -> dict:
    """Read what machine() said on the host that measured, trusting nothing about its text."""
    host = json.loads(text)
    if (type(host) is not dict or {key: type(value) for key, value in host.items()} != HOST
            or not all(str(value).isprintable() and len(str(value)) <= 100 for value in host.values())):
        # Never quote untrusted host text in the public workflow log.
        raise ValueError(f"expected {', '.join(HOST)} of the host that measured")
    return host


def tabulate(matrix, captures: dict, gaps: dict, kind: str) -> tuple[dict, dict]:
    """Give every cell of a matrix its seeds and their spread, or the reason it has none. Return the rows' versions too."""
    versions, cells = {}, {}
    for cell in matrix:
        if cell in gaps:
            if cell in captures or gaps[cell]["status"] not in GAPS:
                raise ValueError(f"contradictory state for {cell.path}")
            cells[str(cell.path)] = gaps[cell]
            continue
        seeds = {str(seed): dict(found) for seed, found in captures[cell].items()}
        for seed in seeds.values():
            if seed.pop("synthetic") != (kind == "synthetic"):
                raise ValueError(f"{cell.path}: synthetic and measured data cannot mix, nor be published")
            if versions.setdefault(cell.adapter, seed["versions"]) != seed.pop("versions"):
                raise ValueError(f"changed versions for {cell.adapter}")
        measured = [seed["metrics"] for seed in seeds.values()]
        cells[str(cell.path)] = dict(
            status="ok", seeds=seeds, summary={key: summarize([values[key] for values in measured]) for key in measured[0]})
    return cells, versions


def header(run_id: str, commit: str) -> dict:
    """Name a run, refusing an ID made for another commit."""
    if not commit.startswith(run_id.rpartition("-")[2]):
        raise ValueError(f"run {run_id} was not measured at commit {commit}")
    return dict(format=FORMAT, run_id=run_id, started_at=started_at(run_id), commit=commit)


def describe(captures: dict[Cell, dict[int, dict]], gaps: dict[Cell, dict], run_id: str, commit: str, kind: str,
             host: dict, seeds: list[int] = SEEDS, contention_reruns=None) -> dict:
    """Build run.json, giving every cell of the matrix either numbers or the reason it has none."""
    contention_reruns = [] if contention_reruns is None else contention_reruns
    validate_contention_reruns(contention_reruns)
    cells, versions = tabulate(matrix(), captures, gaps, kind)
    return dict(
        header(run_id, commit), suite=SUITE, kind=kind, epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=seeds,
        contention_reruns=list(contention_reruns),
        warmup_s=POLICY["warmup_s"], host=host, metrics=CATALOG["metrics"],
        suites={group: dict(CATALOG["suites"][group], scenarios=list(names)) for group, names in GROUPS.items()},
        scenarios={f"{group}/{name}": scenario(group, name) for group, names in GROUPS.items() for name in names},
        adapters={name: dict(CATALOG["adapters"][name], transport=row.transport, topology=row.topology,
                             capabilities=dict(min_latency=row.can_floor_min, max_latency=row.can_cap_max,
                                               decoupled_latency=row.can_decoupled),
                             versions=versions.get(name)) for name, row in ROWS.items()},
        notes=CATALOG["notes"],
        cells=cells,
        **({"tables": registry.tables(), "columns": registry.columns(SCHEMA_VERSION)} if SCHEMA_VERSION > 14 else {}))
