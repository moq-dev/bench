# [S] Enforce per-role ownership, decoded_sizes, and latency bounds in A/V adapter.json

## Goal

Close every single-role omission, spoofing, and silent bound-ignoring loophole
in the A/V `adapter.json` contract (`runner/transport.py`, `runner/matrix.py`,
`runner/simulcast.py`, `runner/__main__.py`) by enforcing explicit per-role
field ownership during `merge()`, making `decoded_sizes` unconditionally
required on all A/V rows, rejecting silent `latency_budget` deviations, and
checking hardware encoder backends per simulcast layer (`AGENTS.md` Rules 2–4)
without altering published Epoch 1 schemas.

## Plan

Grounded in audit of `runner/transport.py`, `runner/matrix.py`,
`runner/simulcast.py`, `runner/__main__.py`, `adapters/`, and
`publish/synthetic.py`:

- `runner/transport.py:31-49` (`merge()`) merges arbitrary keys via
  `known = merged.get(key, value)`. One role can omit `adapter`, `mode`,
  `topology`, `transport`, or its component `versions` and silently inherit the
  other role's values (`adapters/moq-native/adapter.py:424` direct `peer` and
  `adapters/moq-js-direct/run` `server` already omit `transport`/`topology`).
  Worse, an `impaired` receiver could emit `encoded_bytes: {"down": 1}` when
  `peer` omits it, trivially satisfying `2 * crossed >= encoded_bytes`.
- `runner/transport.py:merge()` never rejects the `"synthetic"` marker key in a
  live capture manifest.
- `runner/__main__.py:40-44` (`accept()`) only enforces `native_resolution()`
  when `"decoded_sizes" in manifest or (row.transport == "webrtc-udp" and
  "chromium" in row.components)`. If any MoQ adapter omits `decoded_sizes`,
  resolution-histogram verification is silently skipped. (`publish/synthetic.py`
  omits `decoded_sizes` entirely.)
- `runner/transport.py:143-160` accepts `applied_min_ms: null` or an arbitrary
  wrong integer on a row that advertises `can_floor_min=True` / `can_cap_max=True`,
  and never checks `applied_min_ms == applied_max_ms` when `can_decoupled=False`.
- `runner/simulcast.py:72` checks that each active simulcast layer reports a
  non-empty `encoder` string, but does not apply the hardware-encoder regex from
  `runner/transport.py:114` to each layer.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Encode explicit per-role ownership on `Row` in `runner/matrix.py` (including
  which role owns `encoded_bytes` per mode: sender on `sender` mode, `peer` on
  `receiver` mode for `moq-*` and `webrtc-mediasoup-sfu`, and `impaired` only
  for `webrtc-livekit-sfu` receiver mode where LiveKit reports egress via RTCP
  SR `remote-outbound-rtp`) and enforce it fail-closed in
  `runner/transport.py:merge()` (rejected: keep permissive dict merge; hardcode
  adapter names inside `merge()`).
- ✅ Require `decoded_sizes` unconditionally on every A/V row (all 7 shipped A/V
  adapters already emit it) and fail loud on missing or mismatched
  `latency_budget` readback rather than allowing silent nulls (rejected: keep
  `decoded_sizes` optional on MoQ rows).
- ✅ Update `publish/synthetic.py` to emit valid `decoded_sizes` and `peer`
  shared fields rather than adding synthetic exemptions (rejected: exempt
  synthetic bundles from strict checks).

Implementation steps:

- **Declare per-role ownership and component pins on `Row`** (`runner/matrix.py`,
  `runner/transport.py`):
  - Extend `Row` with explicit per-role component expectations (or mode-aware
    role ownership metadata) and `receiver_bytes_role: Literal["peer", "impaired"]`
    (`"impaired"` for `webrtc-livekit-sfu`, `"peer"` for all other receiver-mode
    rows).
  - Replace the permissive loop in `runner/transport.py:merge()` with explicit
    ownership enforcement:
    - Require BOTH `impaired` and `peer` to report and agree on `adapter`,
      `mode`, `topology`, and `transport`, and reject `"synthetic"` in either
      role's live manifest.
    - Require sender-owned fields (`encoder`, `audio_bitrate_bps`, `opus_mode`,
      `publisher_reports`, `quality_limitation_reason`,
      `quality_limitation_durations`, `cpu_limited_pct`,
      `simulcast.{encodings,sdp_rids,sdp_video_codecs,layers}`,
      `ladder.active_renditions`) to come exclusively from the sending role.
    - Require receiver-owned fields (`decoder`, `decoded_sizes`,
      `receiver.presentation`, `latency_budget`, `ladder.catalog_renditions`) to
      come exclusively from the receiving role.
    - Require `server_pid` (for `relay`/`sfu`) and `simulcast.sfu_rids` (for
      `sfu`) to come exclusively from `peer`.
    - Require `encoded_bytes[cell.direction]` to come exclusively from the
      declared owner role for `(cell.adapter, cell.mode)` and reject any
      `encoded_bytes` injection from the non-owning role.
    - Require `video_codec` and `audio_codec` agreement whenever both roles
      report them, and verify each role's `versions` covers the components that
      role runs.
  - Update `adapters/moq-native/adapter.py` (direct `peer` role) and
    `adapters/moq-js-direct/run` (`server` role) so both roles report live
    `transport` and `topology` matching the impaired role.
- **Require `decoded_sizes` unconditionally and harden `latency_budget` +
  simulcast checks** (`runner/__main__.py`, `runner/transport.py`,
  `runner/simulcast.py`):
  - In `runner/__main__.py:accept()`, remove the conditional branch and call
    `native_resolution(timestamps, manifest.get("decoded_sizes"))`
    unconditionally for every A/V capture.
  - In `runner/transport.py:verify()`:
    - Reject `applied_min_ms != applied_max_ms` when both are non-null on a
      `can_decoupled=False` row.
    - When `min_req` or `max_req` is requested and enforceable by the row—that
      is, `row.can_floor_min` / `row.can_cap_max` holds AND either
      `row.can_decoupled` is true or `min_req is not None and min_req ==
      max_req` (matching stock `moq play` and `@moq/watch`, which support only
      `auto` or a fixed equal delay until `moq#13803`, and honoring `AGENTS.md`
      Rule 3's requirement to report `null` when only one bound is set on a
      `can_decoupled=False` row)—require the corresponding `applied_*_ms` to
      equal the requested value (rejecting silent `null` or mismatched values).
      When `not row.can_decoupled` and `min_req != max_req` (including one-sided
      bounds like `(None, 500)` or `(200, None)`), require both `applied_min_ms`
      and `applied_max_ms` to be `null`.
    - Share the software-only backend check with `runner/simulcast.py` so every
      active `simulcast.layers[*].encoder` also fails loud on hardware encoder
      names or `"unknown"`/`"n/a"`.
- **Update synthetic fixtures and unit tests**:
  - Update `publish/synthetic.py` and `runner/fixtures/av` to populate
    `decoded_sizes` and required per-role fields cleanly.
  - Add negative unit tests in `runner/test_runner.py` and
    `runner/test_simulcast.py` covering missing shared fields on one role,
    non-owning role spoofing `encoded_bytes`/`server_pid`/`decoded_sizes`,
    `"synthetic"` injection in live `merge()`, missing `decoded_sizes` on MoQ
    rows, silent `null` or wrong `applied_*_ms` in `latency_budget` (while
    still accepting `(None, None)` applied bounds on one-sided `(None, 500)`
    diagnostics for `can_decoupled=False` MoQ rows), decoupled bounds on a
    `can_decoupled=False` row, and hardware encoder on a simulcast layer.
  - Run `just check` and `just ci`.

## Hosts

- linux - A/V runner, simulcast, publish, and live MoQ native adapter tests run on Linux

## Related

- [Require per-role component pins and bilateral runtime checks in Voice adapter.json](/quest/m3/harden-voice-manifest-contract.md) - sibling Voice `adapter.json` contract hardening
- [Unify capture, resume, and publish seed verification across A/V and Voice](/quest/m3/unify-seed-bundle-verification.md) - cross-checks `decoded_sizes` against `timeline.jsonl` and `report.json` at publish time
- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - inherits the hardened `Row` ownership and `merge()` rules for Epoch 2 playback arms
