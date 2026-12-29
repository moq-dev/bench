# [S] Verify voice-moq-js reliability after memory fixes

## Goal

Run three consecutive `voice-moq-js` live suites on an uncontended `azure-x64` and `azure-arm` host after the teardown and concurrency fixes, and resolve any remaining adapter-owned failure without changing assertions or media behavior.

## Plan

PR #280 closes interrupted consumers and caps concurrent browser calls at four. Chromium was the largest process group on `azure-x64`. Reducing concurrency from eight to four lowered summed RSS from 12.80 to 6.87 GiB, PSS from 4.55 to 2.60 GiB and cgroup peak from 4.57 to 2.73 GiB. Four calls on `azure-arm` measured 7.40 GiB summed RSS and 3.60 GiB PSS and cgroup peak. These samples show lower aggregate demand on x64. They establish neither a per-call reduction nor the original 3.5 GiB p95 target.

The original audit recorded 224 failures in 528 runs. Some later failures coincided with 497–1,186 ms core waits and 20–37 ms speaker withdrawals. Contention alone cannot rule out an adapter fault. Start each series when `quest gate status` reports no CPU pressure, use the default concurrency cap, record peak memory and pass counts on each host, and retain exact failure traces.

[PR #288](https://github.com/moq-dev/bench/pull/288) recorded three consecutive passes on `azure-arm` at the default four calls (21/21 live tests, 45 captures). The largest observed sums were 7.49 GiB RSS and 3.37 GiB PSS. The highest cgroup peak was 3.41 GiB. Two earlier ARM failures and two x64 failures paired speaker withdrawals with core waits above 20 ms.

The remaining check is three consecutive passes on an uncontended `azure-x64`. Quest admitted runs while the host still had a CPU queue. Obtain a quiet window and retain each call's scheduler evidence alongside any speaker withdrawal before attributing it to the host or adapter. If an adapter fix is needed, verify both architectures again.

## Hosts

- x86_64 - verify the original azure-x64 failure mode
- aarch64 - verify ARM64 RSS and reliability
