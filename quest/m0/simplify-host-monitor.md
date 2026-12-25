# [S] Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor

## Goal

Replace the bespoke 100–400 Hz `/proc/<pid>/task/<tid>/schedstat` thread-wait
profiler in `runner/host.py` with a 1 Hz `psutil` host CPU/idle/steal and
process-tree CPU/RSS monitor while keeping `exclusive()` locking and sustained
contention voiding (`AGENTS.md` Rule 5).

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Replace the `schedstat` per-thread wait profiler with 1 Hz `psutil` host
  idle/steal/RSS monitoring + `exclusive()` flock once
  [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129)'s dedicated
  8-core `nixos` VM is live (rejected: keep the 400 Hz `schedstat` profiler).
  On an isolated VM that owns its cores outright, raising `RLIMIT_NOFILE` to
  65,536 and polling 3 FDs/thread to work around a Linux 6.12 sleep-accounting
  bug adds ~540 LoC of fragile code and overhead during captures without
  improving measurement integrity.

Implementation steps:

- Keep `exclusive()`, `ContendedHost`, `host.jsonl` logging (cumulative host
  CPU/idle/steal, memory, and per-process CPU/RSS for the capture tree), and
  sustained host-saturation voiding (`min_idle_pct` over two consecutive 1 s
  intervals; also void sustained host steal if steal alone breaches the idle
  budget).
- Delete `Files`, `own_choice`, `outside`, `Thread`, `Waits`, and the 10 ms /
  2.5 ms polling loop in `runner/host.py`, plus the `RunQueue` unit tests in
  `runner/test_runner.py`.
- Keep unit tests covering `exclusive()`, `host.jsonl` emission, clock
  regression detection, sustained CPU saturation voiding, and non-zero child
  exit propagation.
- Update `runner/README.md`'s host-evidence section to document the 1 Hz monitor
  and dedicated-VM isolation.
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
