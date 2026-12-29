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

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Leave PR `#246`'s 100–200 Hz `Outside` scanner untouched through the A/V
  Epoch 1 launch (do not patch `#246`'s 1-scan zombie `lost_ns` bug in place),
  then calibrate this 1 Hz monitor from post-vCPU-pinning `nixos` runs
  ([kixel-ai/dotfiles#1943](https://github.com/kixel-ai/dotfiles/issues/1943)
  pinned each `public-bench` VM vCPU 1:1 on Dec 29 00:12Z), delete `#246`'s
  `Outside`/`Waits`/`runner/doctor.py:96-98` `/proc` walk, and update PR
  `#274`'s `host.verify_log()` to the 1 Hz schema in the same PR (rejected:
  churn `runner/host.py` before A/V launch; drop `#239` permanently and keep
  the 486-line 100–200 Hz scanner).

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
  per-thread wait rule), while keeping unscored live Voice suites at `1000` ms,
  so a supervisor stall cannot lengthen a 500 ms blackout unnoticed without
  making unscored live suites flake on busy hosts.
- Delete `Files`, `Outside`, `own_choice`, `outside`, `Thread`, `Waits`, and
  the 10 ms / 2.5 ms polling loop in `runner/host.py` (plus PR `#246`'s
  `/proc/1/stat` check in `runner/doctor.py:96-98` and the `RunQueue` unit
  tests in `runner/test_runner.py`), and update `runner/host.py:verify_log()`
  (added in PR `#274`) and `publish/synthetic.py:host_log()` to validate the 1
  Hz `steal_s`/`capture_cpu_s`/`iowait_s` schema cleanly.
- Add unit tests covering single-second steal spikes, outside-CPU spikes,
  tightened `STEP_LATE_MS`, `exclusive()`, `host.jsonl` emission, clock
  regression detection, sustained saturation voiding, and non-zero child exit
  propagation.
- Update `runner/README.md`'s host-evidence section to document the 1 Hz
  steal/outside-CPU checks, tightened `STEP_LATE_MS`, and dedicated-VM
  isolation.
- Run `just check`.

Parked: parked/m3/simplify-host-monitor @ 39e4d324692b183a70329c18e30b295137d83bc1 (https://github.com/moq-dev/bench/pull/239)

## Waiting

- Maintainer: how should the steal and outside-work limits be calibrated? The rehearsal that holds the evidence is sealed, and agents can't open it. The host's own metrics suggest that a 20 ms steal limit could void healthy captures. What remains: set STEAL_LIMIT_MS and OUTSIDE_LIMIT_MS in runner/host.py from the numbers, delete the quest, run /quest-review. just ci passes 36 of 36.
  - Open the sealed rehearsal and post the script's output (Recommended) - one command with the bundle key, prints host timing and no scores: https://github.com/moq-dev/bench/pull/239#issuecomment-8137296118. If steal shows the made-up waits, pin each of the VM's virtual CPUs and rehearse again before setting that limit
  - Let a one-off job on main open it - no one handles the key, but it needs its own PR that gives the publish environment's key to a new job
  - Keep the 400 Hz profiler - nothing to calibrate, but this simplification is dropped

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - freezes `runner/host.py` through A/V Epoch 1 launch and produces post-vCPU-pinning `nixos` calibration data

## Hosts

- linux - host contention and netns runner tests run on Linux

## Related

- [moq-dev/bench#61](https://github.com/moq-dev/bench/issues/61) - busy-host contention flake on `voice-moq-native`
- [moq-dev/bench#64](https://github.com/moq-dev/bench/issues/64) - busy-host contention flake on `voice-moq-js`
- [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) - keep other work off the benchmark host
- [moq-dev/bench#140](https://github.com/moq-dev/bench/issues/140) - busy-host test flake in `test_both_modes`
