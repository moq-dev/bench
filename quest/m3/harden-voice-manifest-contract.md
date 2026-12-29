# [S] Require per-role component pins and bilateral runtime checks in Voice adapter.json

## Goal

Eliminate silent `adapter.json` pin-bypass and single-role omission loopholes
in the Voice AI runner (`runner/voice/matrix.py`, `runner/voice/contract.py`)
by declaring exact per-role required component pins on `VoiceRow`, enforcing
bilateral `topology`/`codec`/`sdp_features` agreement and runner-side
`red_media` wire proof, rejecting blank/`unknown`/hardware backends and
unrequested `min_latency_ms` floors, and forbidding `"synthetic"` markers in
live captures (`AGENTS.md` Rules 3 and 4) without changing published Voice
schemas.

## Plan

Grounded in audit of `runner/voice/matrix.py`, `runner/voice/contract.py`,
`adapters/voice-*`, and `publish/synthetic_voice.py`:

- Unlike A/V's `Row.components`, `VoiceRow` has **no `components` field**.
  `runner/voice/contract.py:201-208` only checks `if not isinstance(versions,
  dict) or not versions:` and validates whichever keys the adapter included. As
  proven by `publish/synthetic_voice.py:96` passing
  `versions={"caller.synthetic": "0.0.0", "agent.synthetic": "0.0.0"}` for
  every row (including `moq-js-*`, `moq-native-*`, `webrtc-livekit-sfu`,
  `webrtc-pion-p2p`), any Voice adapter that drops `"moq"` or `"moq-relay"`
  from `versions` silently bypasses the `flake.lock` `MOQ_REV` revision check.
- `runner/voice/contract.py:259-290` (`merge_roles()`) checks agreement on only
  6 keys (`adapter`, `transport`, `negotiated_codec`, `sample_rate_hz`,
  `channels`, `max_latency_ms`), omitting `topology` and `codec`
  (`adapters/voice-moq-native/src/agent.rs:141` already omits both), and never
  rejects `"synthetic"` in live captures.
- `runner/voice/contract.py:182-184` checks only `bool(data.get(key))` for
  `encoder_backend`/`decoder_backend` (accepting `"unknown"`, `"n/a"`,
  whitespace, or hardware backends, unlike A/V `runner/transport.py:111-116`).
- On `webrtc-udp`, `verify_adapter()` validates `sdp_features` only on `caller`,
  ignoring `agent.sdp_features`, and never verifies `red_media` wire evidence
  for `webrtc-chrome-tuned` on the runner side (leaving that proof solely inside
  `adapters/voice-webrtc-chrome/manifest.py`).
- On `can_floor_min=True` rows, `verify_adapter()` allows an adapter to report
  an arbitrary unrequested non-zero `min_latency_ms` when `min_latency_ms == 0`
  was requested, or `None` when `min_latency_ms > 0` matches `can_floor_min=False`.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Declare exact `caller_components` and `agent_components` tuples on every
  `VoiceRow` in `runner/voice/matrix.py` and require `verify_adapter()` to match
  those exact per-role component sets (rejecting missing required pins and
  unexpected unpinned extras) (rejected: check only a flat merged `versions`
  set, which cannot tell if `agent` dropped `moq-relay` or `livekit` while
  `caller` reported `moq` or `chromium`).
- ✅ Move `webrtc-chrome-tuned`'s `red_media` packet-level proof check into
  `runner/voice/contract.py` for BOTH `caller` and `agent` (matching the exact
  media-vs-padding rule from PR `#226` so `runner` never trusts the adapter's
  boolean `sdp_features.red` alone) (rejected: keep `red_media` validation only
  inside the untrusted adapter script `adapters/voice-webrtc-chrome/manifest.py`).
- ✅ Update `publish/synthetic_voice.py` to emit real per-role component names
  (with `MOQ_REV` for `moq`/`moq-relay`), bilateral `sdp_features`, and valid
  `red_media` for `webrtc-chrome-tuned` rather than adding synthetic exemptions
  (rejected: keep `caller.synthetic`/`agent.synthetic` with a synthetic bypass).

Implementation steps:

- **Declare exact per-role component pins on `VoiceRow`**
  (`runner/voice/matrix.py`, `runner/voice/contract.py`):
  - Add `caller_components: tuple[str, ...]` and
    `agent_components: tuple[str, ...]` to `VoiceRow` matching every shipped
    Voice adapter's exact runtime pins:
    - `ws-opus`: both `("go", "coder-websocket", "libopus")`; `ws-pcm16`: both
      `("go", "coder-websocket")`.
    - `moq-native-direct`: both `("moq",)`; `moq-native-relay`: caller `("moq",)`,
      agent `("moq", "moq-relay")`.
    - `moq-js-direct`: caller `("moq", "chromium")`, agent `("moq", "bun",
      "web-transport")`; `moq-js-relay`: caller `("moq", "chromium")`, agent
      `("moq", "moq-relay", "bun", "web-transport")`.
    - `webrtc-chrome-default` / `webrtc-chrome-tuned`: both `("chromium",)`.
    - `webrtc-livekit-sfu`: caller `("chromium",)`, agent `("chromium",
      "livekit")`.
    - `webrtc-pion-p2p`: both `("pion",)`.
  - In `verify_adapter()`, verify `versions.keys() == {f"caller.{c}" for c in
    expected.caller_components} | {f"agent.{c}" for c in
    expected.agent_components}` (requiring valid pins and exact `MOQ_REV` on
    every `moq`/`moq-relay` component).
- **Harden `merge_roles()` and bilateral `verify_adapter()` checks**
  (`runner/voice/contract.py`, `adapters/voice-moq-native/src/agent.rs`):
  - Add `"topology"` and `"codec"` to `shared` in `merge_roles()` and reject
    `"synthetic"` on either `caller` or `agent` in live captures. Add
    `"topology"` and `"codec"` to `adapters/voice-moq-native/src/agent.rs`.
  - Share A/V's software-only backend validator (rejecting blank, `"unknown"`,
    `"n/a"`, and hardware accelerator names) for BOTH `caller` and `agent`
    `encoder_backend` / `decoder_backend`.
  - On `webrtc-udp`, validate `sdp_features` on BOTH `caller` and `agent` and
    require agreement across roles. On `webrtc-chrome-tuned`, validate
    `red_media` directly in `verify_adapter()` on BOTH roles (`media_packets > 0`,
    `redundant_packets > 0`, `redundant_blocks > 0`, `2 * redundant_packets >=
    media_packets`, no `error` or `malformed_packets`).
  - Tighten `min_latency_ms` validation: when `min_latency_ms == 0`, reject any
    role reporting a positive non-zero `min_latency_ms` (preventing hidden
    jitter-buffer floors); when `min_latency_ms > 0` and `expected.can_floor_min`,
    require `role_min == min_latency_ms` (or within 1 ms rounding if browser
    readback rounds, rejecting `None` or unrelated values).
  - Verify `agent.peer_history[0]` starts with `IMPAIRED_IP` on every call (and
    matches `caller.hop.local` when `caller.hop.local` is present and not
    rebound).
- **Update synthetic fixtures, test fixtures, and unit tests**:
  - Update `publish/synthetic_voice.py`, `runner/fixtures/voice`, and
    `runner/test_voice.py` fixtures so they satisfy every hardened contract rule
    with zero synthetic bypasses.
  - Add negative unit tests in `runner/test_voice.py` and
    `publish/test_publish.py` proving omission of `moq`/`moq-relay`/`livekit`/
    `pion` from `versions`, `topology`/`codec` mismatch, `"unknown"`/hardware
    backend names, missing `agent.sdp_features` or forged `red_media` on
    `webrtc-chrome-tuned`, unrequested non-zero `min_latency_ms`, and live
    `"synthetic"` injection all fail loud.
  - Run `just check` and `just ci`.

## Hosts

- linux - Voice runner, contract, publish, and Rust/Go/Node adapter tests run on Linux

## Related

- [Enforce per-role ownership, decoded_sizes, and latency bounds in A/V adapter.json](/quest/m3/harden-av-manifest-contract.md) - sibling A/V `adapter.json` contract hardening
- [Unify capture, resume, and publish seed verification across A/V and Voice](/quest/m3/unify-seed-bundle-verification.md) - ensures `publish/voice.py` and `--resume` enforce identical checks
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - updates `moq-native-*` component pins when retired
