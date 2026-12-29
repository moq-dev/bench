# [S] Verify voice-moq-js reliability after memory fixes

## Goal

Run three consecutive `voice-moq-js` live suites on an uncontended `azure-x64` and `azure-arm` host after the teardown and concurrency fixes, and resolve any remaining adapter-owned failure without changing assertions or media behavior.

## Plan

The memory driver and missing consumer teardown are fixed in the implementation PR. The remaining live-suite failures have been rejected by the runner as shared-host contention, with 497–1,186 ms core waits and 20–37 ms speaker withdrawals. Re-run only when `quest gate status` reports no CPU pressure, then retain exact traces for any failure that is not marked host contention.

## Waiting

- Maintainer (action): Run three consecutive live suites on both `azure-x64` and `azure-arm` after those hosts are uncontended, and land the smallest adapter-owned fix if a run fails without a host-contention diagnosis.

## Hosts

- x86_64 - verify the original azure-x64 failure mode
- aarch64 - verify ARM64 RSS and reliability

## Related

- [/quest/m3/narrow-test-cache-and-tier-live-suites.md](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - coordinates live-suite scheduling and cache scopes
