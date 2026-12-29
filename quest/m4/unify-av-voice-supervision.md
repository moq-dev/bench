# [S] Unify duplicated A/V and Voice netns supervision and evidence plumbing

## Goal

Collapse duplicated qdisc counter, wire-series sampling, and phase-step
verification plumbing shared between A/V (`runner/transport.py`) and Voice
(`runner/voice/{network,impairment,contract}.py`) behind shared `runner/netns.py`
helpers—and standardize shared adapter ready/origin/event announcement helpers
for Epoch 2+—without altering retained A/V Epoch 1 or any retained Voice epoch evidence
schemas (`AGENTS.md` Rule 6).

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split from
`/quest/m4/runner-owned-netns-anti-bypass.md` during `/quest-plan`
parallel-unblocking audit):

- ✅ Split the A/V + Voice supervision unification out of
  [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md)
  so Epoch 2 TCP playback plumbing (`/quest/m4/epoch-2-tcp-playback-plumbing.md`)
  waits only on the narrow runner-owned TCP/UDP socket anti-bypass contract,
  while supervision deduplication runs independently in parallel once
  `/quest/m1/site-and-schedule.md` lands (rejected: keep supervision cleanup on
  the critical path blocking Epoch 2 playback arms).

Implementation steps:

- **Deduplicate A/V and Voice `netns` supervision helpers**:
  - Extract shared qdisc counter snapshots, wire-series sampling, and
    phase-step verification helpers out of `runner/transport.py` and
    `runner/voice/{network,impairment,contract}.py` into `runner/netns.py` (or
    a shared runner submodule), preserving read compatibility with retained A/V Epoch 1 and every retained
    Voice epoch evidence bundle (`AGENTS.md` Rule 6).
  - Standardize the shared adapter ready/origin/event announcement helpers
    across A/V and Voice so new Epoch 2+ adapters do not duplicate ad-hoc
    control-dir polling or Unix-socket HTTP boilerplate.
- **Validation**:
  - Add/update unit and two-netns tests in `runner/test_runner.py`,
    `runner/test_voice.py`, and `runner/test_voice_netem.py` verifying
    identical `impairment.report.json` and wire-series invariants across both
    suites.
  - Run `just check` and `just ci` on Linux.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - respects the A/V Epoch 1 pre-launch freeze

## Hosts

- linux - two-netns netem A/V and Voice supervision tests run on Linux

## Related

- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - sibling `runner/netns.py` anti-bypass quest on the Epoch 2 critical path
- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - downstream Epoch 2 consumer of `runner/netns.py`
