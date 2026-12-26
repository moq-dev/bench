"""Attribute host samples to disjoint endpoint and server process trees."""

import json
import math
from pathlib import Path


def keys(*roles):
    return [f"resources.{role}.{metric}" for role in (*roles, "server") for metric in ("cpu_per_s", "peak_rss_mb")]


def owner(pid, processes, roots):
    """The nearest role root wins, so a server and its children never count toward the host endpoint."""
    seen = set()
    while pid in processes:
        if pid in roots:
            return roots[pid]
        if pid in seen:
            raise ValueError("cyclic host process ancestry")
        seen.add(pid)
        pid = processes[pid]["ppid"]
    return None  # Monitor, supervisor or other harness process.


def measure(path: Path, endpoints: dict, hosting: str, server_pid: int | None, window_ms) -> dict:
    """Measure simultaneous role samples within the scored clip or active call."""
    start, end = window_ms
    if not all(type(t) in (int, float) and math.isfinite(t) for t in window_ms) or start >= end:
        raise ValueError("invalid resource window")
    expected = dict(endpoints)
    if server_pid is not None:
        expected["server"] = server_pid
    if any(type(pid) is not int or pid <= 0 for pid in expected.values()) or len(set(expected.values())) != len(expected):
        raise ValueError("invalid or duplicate capture root PID")

    cpu, peak = dict.fromkeys(expected, 0), dict.fromkeys(expected, 0)
    identities, previous = {}, {}
    first = last = None
    existing = set()
    with (path / "host.jsonl").open() as samples:
        for line in samples:
            sample = json.loads(line)
            stamp = sample["time_ns"]
            if stamp / 1e6 < start:
                existing.update(p["pid"] for p in sample["processes"])
                continue
            if stamp / 1e6 > end:
                continue
            processes = {p["pid"]: p for p in sample["processes"]}
            inner = {p["ns_pid"]: p["pid"] for p in processes.values() if p["ns_pid"] is not None}
            if len(processes) != len(sample["processes"]) or len(inner) != sum(p["ns_pid"] is not None for p in processes.values()):
                raise ValueError("duplicate process in host.jsonl")
            if any(pid not in inner for pid in expected.values()):
                if first is None:
                    existing.update(processes)
                continue
            if last is not None and stamp <= last:
                raise ValueError("discontinuous host.jsonl samples")
            roots = {inner[pid]: role for role, pid in expected.items()}
            if identities and roots != identities:
                raise ValueError("capture root changed host PID")
            identities = roots
            if "server" in expected:
                parent = processes[inner[expected["server"]]]["ppid"]
                if owner(parent, processes, roots) != hosting:
                    raise ValueError(f"server is not a child of {hosting}")

            rss = dict.fromkeys(expected, 0)
            for pid, process in processes.items():
                role = owner(pid, processes, roots)
                if role is None:
                    continue
                seconds, size = process["cpu_s"], process["rss_bytes"]
                if (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0
                        or type(size) is not int or size < 0):
                    raise ValueError("invalid host CPU or RSS")
                # Pay only the delta for processes alive at the baseline. Keep the last reading
                # of an exited child, and count a child born later even if sampled only once.
                # A warmup process missed by the baseline walk starts at its first scored reading.
                delta = seconds - previous.get(pid, seconds if pid in existing else 0)
                if delta < 0:
                    raise ValueError("host CPU counter regressed")
                if first is not None:
                    cpu[role] += delta
                previous[pid] = seconds
                rss[role] += size
            for role in expected:
                peak[role] = max(peak[role], rss[role])
            if first is None:
                first = stamp
            last = stamp

    if first == last:
        raise ValueError(f"need two host.jsonl samples with all roots {expected}")
    elapsed = (last - first) / 1e9
    result = dict.fromkeys(keys(*endpoints))
    for role in expected:
        result[f"resources.{role}.cpu_per_s"] = cpu[role] / elapsed
        result[f"resources.{role}.peak_rss_mb"] = peak[role] / 1e6
    return result
