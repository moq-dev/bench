# [M] Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes

## Goal

Fix three network-impairment biases before epoch 1 locks: mirror wireless/cellular
loss and jitter onto A/V reverse ACK/RTCP paths and make Voice blackouts
bidirectional, drop the three uncongested Voice `cellular-*` scenarios from
`voice-epoch-1`, and add `clsact` pre-drop offered-byte accounting alongside
delivered wire bitrate on A/V runs.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Mirror wireless/cellular loss and jitter onto the reverse ACK/RTCP path in
  A/V (`lossy-wifi`, `3g`, `cellular-step`, `cellular-deep`, `screen-share`) and
  make Voice blackouts (`blackout-*`, `pareto-*`, `tts-blackout-*`)
  bidirectional (100% loss both ways), adding zero extra capture runtime
  (rejected: keep A/V `livetok-parity` unidirectional; keep all profiles
  unidirectional with disclosure).
- ✅ Drop the three Voice `cellular-*` scenarios (`cellular-step`,
  `cellular-deep`, `cellular-bursty`) from `voice-epoch-1` until cross-traffic
  bufferbloat is designed for epoch 2 — they never congest the nine Opus rows
  (~56–160 kbps vs 300k–1M caps) and `PACKET = 1200` shrinks Opus queues 8.6×;
  dropping them trims 30 cells / 90 captures from the Voice matrix (rejected:
  inject competing bulk cross-traffic + byte-bounded `tbf`; keep and relabel as
  jitter/grant scenarios).
- ✅ Add a `clsact` pre-drop egress counter on A/V `veth` links (mirroring
  `runner/voice/network.py`) so `impairment.report.json` and `publish/run.py`
  report both kernel-counted offered and delivered link rates, and fix
  `publish/catalog.json`'s misleading `link.bitrate_bps` description (delegated
  maintainer decision).

Implementation steps:

1. **Mirror A/V reverse-path wireless/cellular loss and jitter**:
   - Update A/V profiles under `profiles/epoch-1/`:
     - `livetok-parity/lossy-wifi.toml`: mirror `loss = 0.05` on `[down]`.
     - `livetok-parity/3g.toml`: mirror `loss = 0.005` on `[down]`.
     - `bufferbloat/cellular-step.toml`: mirror `jitter = "3ms"` and
       `jitter_model = "gaussian"` on `[down]`.
     - `bufferbloat/cellular-deep.toml` and `workloads/screen-share.toml`:
       mirror `jitter = "5ms"` and `jitter_model = "gaussian"` on `[down]`.
   - Keep `clean`, `low-bw`, `bw-drop`, `av-bloat`, and `game-stream` reverse
     links unchanged (rate shaping remains on the media direction; only
     wireless loss/jitter is mirrored so ACK/RTCP feedback sees realistic
     wireless conditions).

2. **Make Voice blackouts bidirectional and drop Voice `cellular-*` scenarios**:
   - In `runner/voice/matrix.py` (`VoiceCell.profile_text` / `_steps`) and
     `runner/voice/network.py`, emit and apply the blackout loss transitions
     (`loss = 1.0` at blackout start, `loss = 0.0` at blackout end) on BOTH
     `up` and `down` for every scenario with `blackout_ms` (`blackout-*`,
     `pareto-*`, `tts-blackout-*`), keeping `rate` shaping on the primary
     direction and preserving existing `rebind` and `offered`/`drops` checks.
   - Remove `cellular-step`, `cellular-deep`, and `cellular-bursty` from
     `profiles/voice-epoch-1/policy.toml`, remove the `cellular` group and its
     three scenario entries from `publish/voice.json`, and update
     `runner/test_voice.py`, `runner/test_voice_netem.py`,
     `publish/test_publish.py`, `publish/synthetic_voice.py`, and `site/test/`.
   - Update `quest/m2/voice-harness/epoch-1-verify.md` and
     `quest/m2/voice-site-and-schedule.md` matrix counts to reflect the trimmed
     26-scenario matrix (10 adapters × 26 scenarios, less 5 echo cells without
     a browser and 54 budget cells on the 6 unbudgeted rows = 201 cells × 3
     seeds = 603 captures).
   - Regenerate `runner/fixtures/tc.json` so netem command golden fixtures
     verify exact bidirectional `tc` commands across both A/V and Voice.

3. **Count kernel offered vs delivered A/V wire bytes (`clsact`)**:
   - In `runner/transport.py:supervise()`, install `clsact` + `egress matchall action pass`
     on both `veth-a` (`LINKS["up"]`) and `veth-b` (`LINKS["down"]`), mirroring
     `runner/voice/network.py:29-30`, and record pre-drop egress byte counters
     at the scored-window start and end readings in `impairment.report.json`
     (`verdict.offered_bytes`, monotonic and `>= scored_bytes`).
   - Emit `link.offered_bitrate_bps` beside `link.bitrate_bps` in
     `publish/run.py`, `publish/synthetic.py`, `site/src/lib/data.ts`, and
     `site/src/lib/views.ts` (both kernel-counted identically across every
     stack, never referencing adapter-specific `encoded_bytes`), and correct
     `publish/catalog.json`'s `link.bitrate_bps` description to state that it
     measures delivered (post-drop) wire rate while `link.offered_bitrate_bps`
     measures offered (pre-drop) wire rate entering the impaired queue.

4. **Verify**:
   - Add/update tests in `runner/test_runner.py` (verifying `clsact` offered
     bytes >= delivered bytes under `lossy-wifi` / `cellular-deep`, and
     reverse-path loss/jitter application), `runner/test_voice_netem.py`
     (verifying bidirectional blackout `tc` transitions on both `veth-c` and
     `veth-a`), `runner/test_voice.py`, `publish/test_publish.py`, and
     `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns `tc netem` and `clsact` tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on reverse-path impairment and offered/delivered A/V bitrate accounting
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises the 26-scenario bidirectional-blackout Voice matrix
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on bidirectional Voice blackouts and trimmed matrix
- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - preserves `clsact` counters and bidirectional step support when unifying `PhaseSupervisor`
