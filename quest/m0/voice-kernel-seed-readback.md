# [XS] Verify Voice kernel netem seeds and bidirectional traffic

## Goal

Enforce `AGENTS.md` Rule 2's kernel-readback netem seed and bidirectional
traffic invariants in `runner/voice/impairment.py` and keep synthetic Voice
bundles and fixtures passing that check.

## Plan

Decided 2026-12-26 (pruned from `#213` over-hardening):

- ✅ Keep `seed` identical on `up` and `down` in `voice-epoch-1` and enforce
  kernel readback on both (rejected: derive a distinct reverse-path seed like
  `seed + 1000` now). `voice-epoch-1` blackouts are deterministic 100% loss
  rather than fractional stochastic loss, so keeping one seed closes the
  `AGENTS.md` Rule 2 kernel-readback gap immediately without churning
  `runner/fixtures/tc.json` or conflicting with
  [moq-dev/bench#200](https://github.com/moq-dev/bench/pull/200).
- ✅ Drop Parakeet per-file inner SHA-256 re-hashing, per-cache `flock` unpack
  choreography, prefetch `exclusive()` lock restructuring, atomic adapter build
  rewrites, and `mv --exchange` fallback (rejected: keep cache/build defensive
  over-hardening). The Parakeet archive is already SHA-256 verified by `fetch()`
  under `models/<archive_sha256>/`, single-host runs do not race on first-time
  model unpacks, and Linux `>= 6.13` always supports `RENAME_EXCHANGE`.

Verified gap on `main`:

- A/V `runner/transport.py:verify()` checks positive traffic on both `up` and
  `down` and reads back kernel `tc -j -s qdisc show` `"seed"` on both
  directions, but Voice `runner/voice/impairment.py:verify_impairment()` only
  checks top-level JSON `report["seed"]` and the single primary `direction`,
  never checking kernel-readback `qdisc["options"]["seed"]` on either direction
  or verifying traffic crossed both `up` and `down`.

Implementation steps:

1. **Enforce kernel-readback netem seeds and bidirectional traffic (`runner/voice/impairment.py`)**:
   - Inspect both `up` and `down` in `report["raw"]` and `report["veth"]`:
     - Require `qdisc["kind"] == "netem"`, positive `veth.{up,down}_bytes`,
       positive `raw[way]["tx_bytes"]`, and positive `qdisc["bytes"]` on both
       directions (`AGENTS.md` Rule 2: every run, Clean included, must show
       traffic both ways).
     - Require `qdisc.get("options", {}).get("seed") == seed` (with exact
       `type(...) is int`, guarding against Python `bool` subclasses) on both
       `up` and `down` rather than trusting only top-level `report["seed"]`.
   - Keep the existing `>= 50%` encoded-byte floor on the primary impaired
     `direction`.

2. **Align synthetic bundles and test fixtures (`publish/synthetic_voice.py`, `runner/test_voice.py`, `publish/test_publish.py`)**:
   - Update `publish/synthetic_voice.py:backend()` (which currently omits
     `options.seed` from `qdisc`, unlike `publish/synthetic.py`) and Voice test
     fixtures to emit `options: {"seed": seed}` and positive bytes on both `up`
     and `down`.

3. **Verify**:
   - Add unit tests in `runner/test_voice.py` and `publish/test_publish.py`
     confirming `verify_impairment()` rejects missing/mismatched kernel
     `qdisc.options.seed` on either direction and zero reverse-direction
     traffic, while `publish synthetic` passes.
   - Run `just check` and `just ci`.

## Hosts

- linux - Voice netem verification tests run on Linux

## Related

- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - touches `runner/voice/impairment.py`
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises Voice impairment verification across the full matrix
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - runs `publish/voice.py` verification before upload
