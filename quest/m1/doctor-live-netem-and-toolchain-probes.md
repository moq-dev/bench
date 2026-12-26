# [S] Add live netem/qdisc and stdlib-first dev-shell probes to runner doctor

## Goal

Upgrade `runner/doctor.py` from static checks (`unshare -Urmn true` and version
parsing) to a stdlib-first entry point and real end-to-end Linux readiness
probes that catch missing kernel qdisc modules, container PID/proc limits,
missing dev-shell tools, and network-sensitive host settings before an external
contributor hits cryptic errors on a smoke run, and remove `quest gate`
prerequisites from external-facing runner and adapter docs.

## Plan

Verified gaps in [moq-dev/bench#208](https://github.com/moq-dev/bench/pull/208)'s
initial `runner/doctor.py` and external docs:

- `python3 -m runner doctor` cannot start outside the Nix dev shell it is meant
  to diagnose: `runner/__main__.py` imports `numpy`/`psutil` modules before
  dispatching to `doctor`, and `runner/doctor.py` imports `runner/batch.py`
  (which imports `psutil`), so plain system Python crashes with
  `ModuleNotFoundError` instead of telling the user to run inside `nix develop`.
- `doctor.py` checks only `unshare -Urmn true`, missing three real failure
  modes external Linux contributors encounter:
  1. `unshare -Urmn --pid --fork --kill-child --mount-proc` blocked in nested
     containers or hardened AppArmor/seccomp profiles.
  2. Missing or non-autoloadable kernel modules (`sch_netem`, `sch_tbf`,
     `cls_matchall`, `act_gact`, `veth` — commonly absent in Debian/Ubuntu
     minimal cloud kernels without `linux-modules-extra`), which only blow up
     mid-capture with `RTNETLINK answers: No such file or directory`.
  3. `AF_PACKET` raw sockets inside userns (`adapters/voice-moq-js/evidence.py:Peers`).
- `runner/README.md` (quickstart, Diagnostics, Calibration, and Voice AI
  examples) and all twelve `adapters/*/README.md` files that list local commands
  still prefix copy-paste commands with `quest gate nix develop --command ...`,
  which fails with `quest: command not found` for every external contributor
  who does not install `kixel-ai/quest`.

Implementation steps:

1. **Make `doctor` stdlib-only until the dev-shell check passes (`runner/__main__.py`, `runner/doctor.py`)**:
   - Dispatch `doctor` (and `prefetch` help/arg parsing) in `runner/__main__.py`
     before importing `numpy`/`psutil`-dependent modules (`grader`, `runner.batch`,
     `runner.host`), and remove top-level `runner.batch` import from
     `runner/doctor.py` (reading `MEMORY_BYTES` lazily or keeping a shared
     stdlib-only constant), reading `/proc/meminfo` when `psutil` is absent so
     running `python3 -m runner doctor` with plain system Python prints clean
     `FAIL dev shell: enter the flake dev shell with nix develop --command just doctor`
     diagnostics instead of `ModuleNotFoundError`.

2. **Add live isolated netns/qdisc/socket and dev-shell probes to `runner/doctor.py`**:
   - Run one fast self-cleaning probe subprocess inside `netns.UNSHARE + ("--mount-proc",)`
     that executes `netns.setup()`, installs `tbf`, `netem seed 1`, `clsact` +
     `egress matchall action pass`, reads back `seed == 1` from `tc -j -s qdisc show`,
     and opens an `AF_PACKET` socket on `veth-a`.
   - On failure, print exact kernel/distro remediation guidance (e.g., install
     `linux-modules-extra-$(uname -r)` or load `sch_netem`/`sch_tbf`/`cls_matchall`/`act_gact`/`veth`;
     check AppArmor userns or container `--mount-proc` seccomp policy).
   - Verify the required Nix dev-shell env vars (`BENCH_MOQ_NATIVE`,
     `BENCH_PLAYWRIGHT`, `PLAYWRIGHT_BROWSERS_PATH`, `BENCH_LIVEKIT_CLIENT`,
     `BENCH_MEDIASOUP_SFU`, `MEDIASOUP_WORKER_BIN`, `BENCH_PULSE_LIB`,
     `GRADER_FONT`) and executables (`ffmpeg` with `libvmaf`, `libx264`,
     `libopus` filters/encoders; `visqol`; `livekit-server`; `pulseaudio`;
     `node`; `bun`; `go`; `cargo`).
   - Print informational diagnostics for `net.ipv4.tcp_congestion_control`,
     CPU scaling governor, offline Voice Go/Cargo module cache notes, and
     `nix develop --accept-flake-config` for binary caches.

3. **Clean up external-contributor docs**:
   - Replace `quest gate nix develop --command ...` across `runner/README.md`
     and `adapters/*/README.md` with plain `nix develop --command ...` (keeping
     `quest gate` documented solely for maintainers using `quest`).
   - In `publish/README.md` and `site/README.md`, switch `upload`, `pull`,
     `diff`, `report`, `synthetic`, and site commands to
     `nix develop .#publish --command ...` while keeping `publish check` on the
     full `nix develop --command ...` shell so it runs alongside the full
     shaper/grader toolchain (`iproute2`, `ffmpeg-full`, `visqol`, `onnxruntime`,
     `sherpa-onnx`).

4. **Verify**:
   - Add unit and Linux namespace tests in `runner/test_runner.py` exercising
     stdlib-only `doctor` startup (with `psutil`/`numpy` blocked), the live
     netns/qdisc/`AF_PACKET` probe, and missing dev-shell env var detection.
   - Run `just check` and `just ci`.

## Waiting

- moq-dev/bench: [moq-dev/bench#208](https://github.com/moq-dev/bench/pull/208) is merged so `runner/doctor.py` exists on `main` without rebase conflicts. Check: PR #208 is merged on `main`.

## Hosts

- linux - live netns, qdisc, and `AF_PACKET` doctor probes run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - introduces the initial `runner/doctor.py` extended here
- [Fix external Linux host isolation, batch CPU detection, and local moq overrides](/quest/m0/external-linux-isolation-and-moq-override.md) - isolates `XDG_RUNTIME_DIR` and proxy/env variables inside the capture namespace
- [Publish full host, toolchain, corpus provenance and chart statistics](/quest/m1/peer-review-provenance-and-chart-credibility.md) - depends on `publish check` running in the full dev shell to inspect shaper/grader versions
