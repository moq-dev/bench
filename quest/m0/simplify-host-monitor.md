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

Implementation steps:

- Keep `exclusive()`, `ContendedHost`, `host.jsonl` logging (cumulative host
  CPU/idle/steal, memory, and per-process CPU/RSS for the capture tree), and
  sustained host-saturation voiding (`min_idle_pct` over two consecutive 1 s
  intervals).
- Catch short sub-second contention at 1 Hz without `schedstat` FD polling:
  void a capture if any single 1 s interval observes hypervisor `steal_s` delta
  above 20 ms or outside host CPU (`host_busy_delta - tree_cpu_delta`,
  accounting for the monitor's own CPU) above a tight threshold (e.g. 100 ms of
  CPU time), so a 300 ms Nix build or host VM stall cannot slip into a published
  run. Verify recorded runs on the dedicated `nixos` VM pass cleanly under
  these bounds before landing.
- Tighten `STEP_LATE_MS` in `runner/netns.py` from `1000` ms to `100` ms (and
  update its comment, which currently relies on the deleted per-thread wait
  rule), so a supervisor stall cannot lengthen a 500 ms blackout unnoticed.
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

- [moq-dev/bench#61](https://github.com/moq-dev/bench/issues/61) - busy-host contention flake on `voice-moq-native`
- [moq-dev/bench#64](https://github.com/moq-dev/bench/issues/64) - busy-host contention flake on `voice-moq-js`
- [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) - keep other work off the benchmark host
- [moq-dev/bench#140](https://github.com/moq-dev/bench/issues/140) - busy-host test flake in `test_both_modes`
