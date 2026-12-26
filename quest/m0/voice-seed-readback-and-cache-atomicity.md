# [S] Verify Voice kernel netem seeds, bidirectional traffic, and atomic cache unpacking

## Goal

Enforce `AGENTS.md` Rule 2's kernel-readback netem seed and bidirectional
traffic invariants in the Voice runner and publisher, make Parakeet model cache
unpacking and adapter builds atomic and hash-verified under concurrent access,
and remove the lock TOCTOU gap around Voice prefetching.

## Plan

Verified gaps on `main`:

- A/V `runner/transport.py:verify()` checks `bytes > 0` on both `up` and `down`
  and reads back the kernel's `tc -j -s qdisc show` `"seed"` option on both
  directions, but Voice `runner/voice/impairment.py:verify_impairment()` only
  checks the top-level JSON `report["seed"]` and one direction's `raw[direction]`,
  never checking kernel-readback `qdisc["options"]["seed"]` on either direction
  or verifying traffic crossed both `up` and `down`.
- `grader/voice/model.py:model_dir()` unpacks into a fixed path
  `.sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.staged`, deletes `unpacked`
  before renaming `staged` (crash window leaves a missing/partial cache, and
  concurrent callers race on the same `.staged` path), and trusts existing
  unpacked files by filename presence alone without SHA-256 verification.
- `runner/voice/run.py:main()` acquires `exclusive()`, runs `model_dir()` and
  `perceptual.prefetch()`, releases `exclusive()`, and then re-acquires it in
  `run_voice()`. `runner/__main__.py:main()` calls `perceptual.prefetch()`
  before validating destination/arguments or taking `exclusive()`.
- `adapters/voice-webrtc-pion/build`, `adapters/voice-websocket-tcp/build`, and
  `adapters/webrtc-mediasoup-sfu/build` write directly to final `.tmp/` paths
  instead of staging and renaming atomically, and `adapters/moq-js-build` uses
  `mv --exchange` unconditionally (failing on filesystems without
  `RENAME_EXCHANGE`).

Implementation steps:

1. **Enforce kernel-readback netem seeds and bidirectional traffic in Voice (`runner/voice/impairment.py`, `publish/voice.py`)**:
   - In `runner/voice/impairment.py:verify_impairment()`, inspect BOTH `up` and
     `down` in `report["raw"]` and `report["veth"]`:
     - Require `qdisc["kind"] == "netem"` and positive transmitted/veth bytes
       on both `up` and `down` (`AGENTS.md` Rule 2: every run, Clean included,
       must show traffic both ways).
     - Require `qdisc["options"].get("seed")` on both `up` and `down` to match
       the expected deterministic seed read back from the kernel (never trusting
       only the top-level echoed `report["seed"]`).
   - Because `publish/voice.py:capture()` calls `verify_impairment()`, this
     automatically enforces the same checks at publication time with zero
     `SCHEMA_VERSION` change.

2. **Make Parakeet model unpacking atomic and SHA-256 verified (`grader/voice/model.py`, `runner/__main__.py`, `runner/voice/run.py`)**:
   - Pin the SHA-256 digests of the 4 extracted Parakeet files
     (`encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx`,
     `tokens.txt`) in `grader/voice/model.py` and verify them on every
     `model_dir()` call (re-extracting cleanly from the hash-verified archive
     if missing or corrupt, matching `grader/stamp.py:fetch()`'s verification
     guarantee).
   - Replace the fixed `.staged` directory and delete-before-rename sequence
     with a per-cache `flock` plus a unique sibling `TemporaryDirectory`
     extracted and moved atomically into place, tolerating concurrent callers
     safely without corrupting an active reader.
   - Move `perceptual.prefetch()` and `model_dir()` inside `run()` /
     `run_voice()` after argument/destination validation under the single
     `exclusive()` session (eliminating the lock release/re-acquire window in
     `runner/voice/run.py:main()`).

3. **Make adapter build outputs atomic and filesystem-portable**:
   - Update `adapters/voice-webrtc-pion/build`,
     `adapters/voice-websocket-tcp/build`, and
     `adapters/webrtc-mediasoup-sfu/build` to write into a sibling temp file
     and `mv` atomically into `.tmp/<target>` under their existing `flock`.
   - Update `adapters/moq-js-build` to fall back to a locked two-step swap
     (`mv "$out" "$tmp/old" && mv -T out "$out"`) if `mv --exchange` is
     unsupported on the host filesystem.

4. **Verify**:
   - Add unit tests in `runner/test_voice.py` and `runner/test_voice_netem.py`
     confirming `verify_impairment()` rejects missing/mismatched kernel
     `qdisc.options.seed` on either direction and zero reverse-direction traffic.
   - Add unit tests in `grader/test_voice.py` covering concurrent `model_dir()`
     unpacks and corrupted unpacked ONNX file detection/recovery.
   - Add unit tests in `runner/test_build.py` verifying atomic build output
     replacement and `moq-js-build` behavior when `mv --exchange` fails.
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: should Voice derive a distinct reverse-path netem seed for `down` (matching the A/V reverse-path seed decision in [moq-dev/bench#200](https://github.com/moq-dev/bench/pull/200)), or keep `seed` identical on `up` and `down` in `voice-epoch-1`?
  - Keep `seed` identical on `up` and `down` in `voice-epoch-1` and enforce kernel readback on both (Recommended) - `voice-epoch-1` blackouts are deterministic 100% loss rather than stochastic fractional loss, avoids changing `runner/fixtures/tc.json` or conflicting with [moq-dev/bench#200](https://github.com/moq-dev/bench/pull/200), and closes the missing kernel-readback verification immediately.
  - Derive a distinct reverse-path seed (e.g. `seed + 1000`) on `down` now - decouples bidirectional PRNG streams ahead of `voice-epoch-2` lossy-downlink scenarios, at the cost of updating `runner/fixtures/tc.json` and coordinating with [moq-dev/bench#200](https://github.com/moq-dev/bench/pull/200).

## Hosts

- linux - Voice netem verification and flock concurrency tests run on Linux

## Related

- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - touches `runner/voice/impairment.py` and `runner/fixtures/tc.json`
- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - shares cache resolution in `grader/voice/model.py` and `runner/`
