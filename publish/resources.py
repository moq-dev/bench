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


def measure(path: Path, endpoints: dict, hosting: str, manifest: dict, *, window_ms=None) -> dict:
    """Measure over scored A/V snapshots or the shared lifetime of the Voice roles."""
    expected = dict(endpoints)
    if manifest["topology"] in ("relay", "sfu"):
        expected["server"] = manifest["peer" if window_ms else "agent"]["server_pid"]
    if any(type(pid) is not int or pid <= 0 for pid in expected.values()) or len(set(expected.values())) != len(expected):
        raise ValueError("invalid or duplicate capture root PID")

    cpu, peak = dict.fromkeys(expected, 0), dict.fromkeys(expected, 0)
    identities, previous = {}, {}
    first = last = None
    ended = False
    with (path / "host.jsonl").open() as samples:
        for line in samples:
            sample = json.loads(line)
            stamp = sample["time_ns"]
            if window_ms and not window_ms[0] <= stamp / 1e6 <= window_ms[1]:
                continue
            processes = {p["pid"]: p for p in sample["processes"]}
            inner = {p["ns_pid"]: p["pid"] for p in processes.values() if p["ns_pid"] is not None}
            if len(processes) != len(sample["processes"]) or len(inner) != sum(p["ns_pid"] is not None for p in processes.values()):
                raise ValueError("duplicate process in host.jsonl")
            missing = [role for role, pid in expected.items() if pid not in inner]
            if missing:
                if window_ms:
                    raise ValueError(f"missing {', '.join(missing)} root in scored host.jsonl")
                ended = first is not None
                continue
            if ended or (last is not None and stamp <= last):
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
                delta = seconds - previous.get(pid, 0)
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
