# [S] Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor

## Goal

Replace the bespoke 100–400 Hz `/proc/<pid>/task/<tid>/schedstat` thread-wait
profiler in `runner/host.py` with a 1 Hz `psutil` host monitor that still voids
short sub-second preemption or outside CPU spikes and tightens `STEP_LATE_MS`,
preserving `AGENTS.md` Rule 5 without `/proc` FD-pool polling.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Replace the 400 Hz `schedstat` per-thread wait profiler with a 1 Hz
  `psutil` monitor + `exclusive()` flock once
  [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129)'s dedicated
  8-core `nixos` VM is live (rejected: keep the 400 Hz `schedstat` profiler).
  On an isolated VM that owns its cores outright, raising `RLIMIT_NOFILE` to
  65,536 and polling 3 FDs/thread to work around a Linux 6.12 sleep-accounting
  bug adds ~540 LoC of fragile code and overhead during captures.
- ✅ Derive the 1 Hz `steal_s` and outside-CPU void thresholds empirically from
  recorded runs on the dedicated `nixos` VM before deleting the 20 ms
  `schedstat` wait rule, keeping `STEP_LATE_MS = 100` ms (rejected: hardcode
  20 ms steal / 100 ms outside-CPU thresholds up front; drop this quest and keep
  the 400 Hz `schedstat` profiler).

Implementation steps:

- Inspect recorded full-matrix runs on the dedicated `nixos` VM first: verify
  observed `max_wait` stays within the 20 ms limit and measure clean VM
  baseline `steal_s` and outside host CPU (`host_busy_delta - tree_cpu_delta`,
  excluding the monitor's own CPU) per 1 s interval so the enforced 1 Hz void
  thresholds are grounded in measured VM behavior and the 20 ms Opus packet
  period rather than arbitrary constants.
- Keep `exclusive()`, `ContendedHost`, `host.jsonl` logging (cumulative host
  CPU/idle/steal, memory, and per-process `pid`/`ppid`/`ns_pid`/CPU/RSS for the
  capture tree), and sustained host-saturation voiding (`min_idle_pct` over two
  consecutive 1 s intervals).
- Add single-interval 1 Hz void checks for hypervisor `steal_s` and outside
  host CPU using the VM-calibrated thresholds so short sub-second preemption or
  a stray 300 ms build cannot slip into a published run.
- Tighten `STEP_LATE_MS` in `runner/netns.py` from `1000` ms to `100` ms for
  real runs (and update its comment, which currently relies on the deleted
  per-thread wait rule), while keeping unscored live Voice suites at `1000` ms
  (see
  [voice-live-impairment-margin](/quest/m0/voice-live-impairment-margin.md)),
  so a supervisor stall cannot lengthen a 500 ms blackout unnoticed without
  making unscored live suites flake on busy hosts.
- Delete `Files`, `own_choice`, `outside`, `Thread`, `Waits`, and the 10 ms /
  2.5 ms polling loop in `runner/host.py`, plus the `RunQueue` unit tests in
  `runner/test_runner.py`.
- Add unit tests covering single-second steal spikes, outside-CPU spikes,
  tightened `STEP_LATE_MS`, `exclusive()`, `host.jsonl` emission, clock
  regression detection, sustained saturation voiding, and non-zero child exit
  propagation.
- Update `runner/README.md`'s host-evidence section to document the 1 Hz
  steal/outside-CPU checks, tightened `STEP_LATE_MS`, and dedicated-VM
  isolation.
- Run `just check`.

## Waiting

- moq-dev/bench: [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129) is merged and the dedicated 8-core `nixos` measuring VM is online so published captures no longer share cores with other workloads.

## Hosts

- linux - host contention and netns runner tests run on Linux

## Related

- [Lengthen live Voice synthetic replies and keep 1,000 ms step margin](/quest/m0/voice-live-impairment-margin.md) - keeps unscored live Voice suites at 1,000 ms step-delay tolerance while real runs tighten to 100 ms
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - relies on `ppid` and `ns_pid` staying in `host.jsonl` per-process entries
- [moq-dev/bench#61](https://github.com/moq-dev/bench/issues/61) - busy-host contention flake on `voice-moq-native`
- [moq-dev/bench#64](https://github.com/moq-dev/bench/issues/64) - busy-host contention flake on `voice-moq-js`
- [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) - keep other work off the benchmark host
- [moq-dev/bench#140](https://github.com/moq-dev/bench/issues/140) - busy-host test flake in `test_both_modes`
