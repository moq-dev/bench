# [S] Verify voice-moq-js reliability after memory fixes

## Goal

Run three consecutive `voice-moq-js` live suites on an uncontended `azure-x64` and `azure-arm` host after the teardown and concurrency fixes, and resolve any remaining adapter-owned failure without changing assertions or media behavior.

## Plan

PR #280 closes interrupted consumers and caps concurrent browser calls at four. Chromium was the largest process group on `azure-x64`. Reducing concurrency from eight to four lowered summed RSS from 12.80 to 6.87 GiB, PSS from 4.55 to 2.60 GiB and cgroup peak from 4.57 to 2.73 GiB. Four calls on `azure-arm` measured 7.40 GiB summed RSS and 3.60 GiB PSS and cgroup peak. These samples show lower aggregate demand on x64. They establish neither a per-call reduction nor the original 3.5 GiB p95 target.

The original audit recorded 224 failures in 528 runs. Some later failures coincided with 497–1,186 ms core waits and 20–37 ms speaker withdrawals. Contention alone cannot rule out an adapter fault. Start each series when `quest gate status` reports no CPU pressure, use the default concurrency cap, record peak memory and pass counts on each host, and retain exact failure traces.

Parked: parked/m3/fix-voice-moq-js-memory-and-flakes @ c855540c827ebca6fb542176f0721a707fd385b8 (https://github.com/moq-dev/bench/pull/288)

## Hosts

- x86_64 - verify the original azure-x64 failure mode
- aarch64 - verify ARM64 RSS and reliability


## Waiting

- Maintainer: Blocked on uncontended azure-x64 verification. Three ARM passes completed at default four-call cap with 21/21 live tests. On x64, one pass completed 12/12 discovery tests, while three admitted attempts failed with exact host-contended traces: 646 ms core wait with 20.82 ms speaker withdrawal, 360 ms wait with 96.75 ms withdrawal, and 1,130 ms wait with a 3,482 ms netem schedule slip. A fourth attempt never reached capture because the SSH wrapper inherited the Tailscale cgroup. The x64 host repeatedly reports a CPU queue or pressure, so these runs cannot establish an adapter fault or satisfy the required three consecutive uncontended passes. Evidence is retained under /home/kixelated/work/bench/.tmp/voice-288-evidence. Remaining work is to run three consecutive x64 passes during a genuinely quiet window, then delete this quest file, update validation, and run quest-review.
