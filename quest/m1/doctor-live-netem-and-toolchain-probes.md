# [S] Add live netem/qdisc, /dev/shm, and dev-shell probes to runner doctor

## Goal

Upgrade `runner/doctor.py` from static checks (`unshare -Urmn true` and version
parsing) to real end-to-end Linux readiness probes that catch missing kernel
qdisc modules, container PID/proc/shm limits, missing dev-shell tools, and
network-sensitive host settings before an external contributor wastes time on a
broken smoke run, and remove `quest gate` prerequisites from external-facing
runner/adapter docs.

## Plan

Verified gaps in [moq-dev/bench#208](https://github.com/moq-dev/bench/pull/208)'s
initial `runner/doctor.py` and external docs:

- `doctor.py` checks only `unshare -Urmn true`, missing five real failure modes
  external Linux contributors encounter:
  1. `unshare -Urmn --pid --fork --kill-child --mount-proc` blocked in nested
     containers or hardened AppArmor/seccomp profiles.
  2. Missing or non-autoloadable kernel modules (`sch_netem`, `sch_tbf`,
     `cls_matchall`, `act_gact`, `veth` — commonly absent in Debian/Ubuntu
     minimal cloud kernels without `linux-modules-extra`), which only blow up
     mid-capture with `RTNETLINK answers: No such file or directory`.
  3. `AF_PACKET` raw sockets inside userns (`adapters/voice-moq-js/evidence.py:Peers`).
  4. Small `/dev/shm` (e.g. Docker's 64 MB default), which causes headless
     Chromium to crash with `SIGBUS` during 720p30 capture.
  5. Running `python3 -m runner doctor` outside `nix develop` (missing
     `BENCH_MOQ_NATIVE`, `BENCH_PLAYWRIGHT`, `PLAYWRIGHT_BROWSERS_PATH`,
     `BENCH_LIVEKIT_CLIENT`, `BENCH_MEDIASOUP_SFU`, `MEDIASOUP_WORKER_BIN`,
     `BENCH_PULSE_LIB`, `GRADER_FONT`, `visqol`, `livekit-server`,
     `pulseaudio`, or `ffmpeg` without `libvmaf`/`libx264`/`libopus`).
- `runner/README.md` (quickstart, Diagnostics, Calibration, and Voice AI examples)
  and `adapters/moq-native/README.md` still prefix copy-paste commands with
  `quest gate nix develop --command ...`, which fails with
  `quest: command not found` for every external contributor who does not
  install `kixel-ai/quest`.

Implementation steps:

1. **Add live isolated netns/qdisc/socket probe to `runner/doctor.py`**:
   - Run one fast self-cleaning probe subprocess inside `netns.UNSHARE + ("--mount-proc",)`
     that executes `netns.setup()`, installs `tbf`, `netem seed 1`, `clsact` +
     `egress matchall action pass`, reads back `seed == 1` from `tc -j -s qdisc show`,
     and opens an `AF_PACKET` socket on `veth-a`.
   - On failure, print exact kernel/distro remediation guidance (e.g., install
     `linux-modules-extra-$(uname -r)` or load `sch_netem`/`sch_tbf`/`cls_matchall`/`act_gact`/`veth`;
     check AppArmor userns or container `--mount-proc` seccomp policy).

2. **Add `/dev/shm`, dev-shell environment, and codec/binary probes to `runner/doctor.py`**:
   - Check `/dev/shm` available space and fail/warn if `< 256 MB` (noting
     Docker `--shm-size=1g` remediation for headless Chromium).
   - Verify the required Nix dev-shell env vars (`BENCH_MOQ_NATIVE`,
     `BENCH_PLAYWRIGHT`, `PLAYWRIGHT_BROWSERS_PATH`, `BENCH_LIVEKIT_CLIENT`,
     `BENCH_MEDIASOUP_SFU`, `MEDIASOUP_WORKER_BIN`, `BENCH_PULSE_LIB`,
     `GRADER_FONT`) and executables (`ffmpeg` with `libvmaf`, `libx264`,
     `libopus` filters/encoders; `visqol`; `livekit-server`; `pulseaudio`;
     `node`; `bun`; `go`; `cargo`), telling users outside the shell to run
     `nix develop --command just doctor`.
   - Print informational diagnostics for `net.ipv4.tcp_congestion_control`,
     CPU scaling governor, and offline Voice Go/Cargo module cache notes (and
     note `nix develop --accept-flake-config` for binary caches).

3. **Clean up external-contributor docs**:
   - Replace `quest gate nix develop --command ...` in external-facing examples
     in `runner/README.md` and `adapters/moq-native/README.md` with plain
     `nix develop --command ...` (keeping `quest gate` documented solely for
     maintainers using `quest`), and use `nix develop .#publish --command ...`
     in `publish/README.md` / `site/README.md` where the full browser/Rust/Go
     shell is unnecessary.

4. **Verify**:
   - Add unit and Linux namespace tests in `runner/test_runner.py` exercising
     the live `doctor` netns/qdisc probe, missing dev-shell env var detection,
     and low-`/dev/shm` warning/failure reporting.
   - Run `just check` and `just ci`.

## Waiting

- moq-dev/bench: [moq-dev/bench#208](https://github.com/moq-dev/bench/pull/208) is merged so `runner/doctor.py` exists on `main` without rebase conflicts. Check: PR #208 is merged on `main`.

## Hosts

- linux - live netns, qdisc, and `/dev/shm` doctor probes run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - introduces the initial `runner/doctor.py` extended here
- [Fix external Linux host isolation, batch CPU detection, and local moq overrides](/quest/m0/external-linux-isolation-and-moq-override.md) - ensures `netns.setup()` works cleanly on hosts without `/run/netns`
