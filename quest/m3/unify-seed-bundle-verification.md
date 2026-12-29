# [M] Unify capture, resume, and publish seed verification across A/V and Voice

## Goal

Eliminate verification drift between live capture acceptance, diagnostic
`--resume` rechecks, and `publish` re-verification by collapsing all three call
sites onto one shared pure-function `verify_seed()` per suite
(`runner/bundle.py` and `runner/voice/bundle.py`) and closing every verified
evidence gap (`presentation.json` payloads, Voice `tts_handoff_ms` synthesis
pacing, Voice `wire_bytes_series.jsonl`, A/V and Voice timeline consistency,
and eager Voice cross-seed version pinning) (`AGENTS.md` Rules 2, 4, 5, and 6).

## Plan

Grounded in audit of `runner/__main__.py`, `runner/bundle.py`,
`runner/presentation.py`, `runner/voice/{run,bundle,contract,impairment,presentation}.py`,
`publish/{run,voice,synthetic,synthetic_voice}.py`:

- Today three separate code paths (`accept()`, `--resume` `recheck()`, and
  `publish/{run,voice}.py:capture()`) each hand-roll a different subset of
  checks, creating recurring silent gaps:
  1. `presentation.json`: `publish/run.py:117` and `publish/voice.py:98` check
     only `(plane, source)` and never re-validate `observed` (60 Hz refresh,
     30 ms speaker, zero `speaker_withdrawn_ms`, `decoded_frames`), `device`,
     `applied` delays, agreement with `adapter.json`, or native
     `raw_timestamps.origin_ms == impairment.origin_ms`. Both `recheck()` paths
     skip `presentation.json` entirely. (`publish/synthetic.py:196` and
     `synthetic_voice.py:213` omit `observed`/`applied` completely.)
  2. Voice `tts_handoff_ms`: `adapter.json["agent"]["tts_handoff_ms"]` is
     published for every Voice seed, yet `publish/voice.py` and Voice
     `recheck()` never re-check its chunk count, schedule monotonicity, or
     median/worst lag (`<= 100 ms` / `<= 500 ms`).
  3. Voice `wire_bytes_series.jsonl`: shipped in every Voice seed, yet never
     validated anywhere (unlike A/V `verify_wire`). `publish/synthetic_voice.py:224`
     literally writes `{"note": "SYNTHETIC..."}` with zero timestamps or bytes
     and passes `publish check`.
  4. Timelines & `decoded_sizes`: `publish/run.py` never parses or validates
     `timeline.jsonl` (nor checks `decoded_sizes` / `resolution_histogram`
     consistency—`publish/synthetic.py`'s shared `timeline.jsonl` disagrees
     with Clean's `resolution_histogram`), and `publish/voice.py` never checks
     `voice-timeline.jsonl` / `reply-timeline.jsonl` schema, monotonic
     `sample_10ms`, `epoch`/`schema_version`, or coverage consistency.
  5. `publish/run.py:111-113` relies on brittle exception-string matching
     (`if "wire series" in str(error)`) around `transport.verify()`.
  6. `runner/voice/run.py` never checks cross-seed component version consistency
     during capture (unlike A/V `runner/__main__.py:146`), failing only hours
     later at `publish`.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Introduce ONE shared pure-function `verify_seed(...)` in `runner/bundle.py`
  (A/V: `verify_seed(path, cell, seed, *, diagnostic=False, preview=False)`)
  and `runner/voice/bundle.py` (Voice: `verify_seed(path, cell, seed, *,
  min_latency_ms=None, max_latency_ms=None, diagnostic=False, preview=False)`,
  carrying Voice's diagnostic latency overrides since `VoiceCell` has no latency
  fields) called by `accept()`, `recheck()`, and `publish/{run,voice}.py:capture()`,
  updating `runner/batch.py:100` to pass `seed` into `accept(cell, seed, work,
  destination)` so capture acceptance, diagnostic resume, and public upload
  cannot drift (rejected: patch each of the three call sites independently,
  which guarantees future drift).
- ✅ Bring `publish/synthetic.py` and `publish/synthetic_voice.py` into full
  structural compliance with `verify_seed()` (real `wire_bytes_series.jsonl`,
  full `presentation.json`, consistent `timeline.jsonl` / `decoded_sizes`, and
  matching `tts_handoff_ms` duration) with zero synthetic exemptions in the
  verifier (rejected: skip checks when `"synthetic" in manifest`).
- ✅ Invoke `host.verify_log()` inside `verify_seed()` for both suites.

Implementation steps:

- **Add shared verification primitives for presentation, synthesis handoffs,
  Voice wire series, and timelines**:
  - `runner/presentation.py`: add `verify_presentation(cell, seed, manifest,
    impairment, presentation, frame_count)` verifying `plane == "user"`,
    `source == cell.presentation`, `device == DEVICE`, browser `observed`
    (calling `check()` and asserting `observed == manifest["receiver"]["presentation"]`),
    or native `applied` (`refresh_ms`, `scanout_ms`, `audio_output_ms`, seed
    `phase_ms`) plus `raw_timestamps["origin_ms"] == impairment["origin_ms"]`
    and `len(raw_timestamps["video"]) == frame_count`.
  - `runner/voice/presentation.py`: add `verify_presentation(row, kind,
    manifest, presentation, window)` verifying `uplink == {"plane": "agent",
    "source": "hand-off"}`, `downlink` plane/source/device, browser `observed`
    (`check_speaker` or `{"device": "room"}` in `aec`, matching
    `manifest["presentation"]`), native `applied.audio_output_ms == 30`, and
    finite `active_ms` inside `window`.
  - `runner/voice/contract.py`: factor pure `verify_handoffs(handoffs, *,
    transport, reply_ms, speed, window=None)` out of `verify_synthesis()` so
    `verify_seed()` re-verifies `adapter.json["agent"]["tts_handoff_ms"]`
    against the pinned reply duration (or `reply-timeline.jsonl` length) and
    capture clock window without needing unpublished `agent.events.jsonl`.
  - `runner/voice/impairment.py`: add `verify_wire_series(path, report)`
    requiring non-empty JSONL with strictly increasing `timestamp_ms`,
    non-decreasing integer `up_bytes`/`down_bytes`, and final row totals
    matching `backend.json["veth"]`, returning `(first_ms, last_ms)` for
    presentation/handoff window checks.
  - Add timeline validators:
    - A/V (`runner/bundle.py`): verify `timeline.jsonl` rows have monotonic
      `capture_index`/`capture_ms`, valid `phase`, `width`/`height`,
      `resolution_histogram` of steady rows matches `report.json`,
      `unreadable_frames` matches `report.json`, and `decoded_sizes`
      matches all timeline frame sizes.
    - Voice (`runner/voice/bundle.py`): verify `voice-timeline.jsonl` and
      `reply-timeline.jsonl` rows match `(EPOCH, SCHEMA_VERSION, SUITE)`,
      contiguous `sample_10ms`, boolean `matched`, and consistent coverage.
- **Collapse `accept()`, `recheck()`, and `publish/*/capture()` onto
  `verify_seed()`**:
  - `runner/bundle.py:verify_seed(path, cell, seed, *, diagnostic=False,
    preview=False)` and `runner/voice/bundle.py:verify_seed(path, cell, seed, *,
    min_latency_ms=None, max_latency_ms=None, diagnostic=False, preview=False)`:
    hash required evidence, reject unexpected files (allowing `.verified.json`
    only when `diagnostic` or `preview`), verify `profile.toml`, adapter
    manifest (using the supplied `min_latency_ms`/`max_latency_ms` overrides for
    Voice diagnostics, or the scenario policy defaults when `None`), impairment
    report + wire series, `presentation.json`, `report.json`, timelines,
    `transcript.json` (Voice), Clean gate, and `host.verify_log()` when present.
  - Update `runner/batch.py:100` (and its callers/tests in `runner/__main__.py`,
    `runner/voice/run.py`, and `runner/test_batch.py`) so `accept(cell, seed,
    work, destination)` receives `seed` directly, and pass the effective
    diagnostic `min_latency_ms`/`max_latency_ms` into Voice `accept()` and
    `recheck()`.
  - Replace duplicated checks in `runner/__main__.py:{accept,recheck}`,
    `runner/voice/run.py:{accept,recheck}`, `publish/run.py:capture`, and
    `publish/voice.py:capture` with direct calls to `verify_seed()` (removing
    the `"wire series" in str(error)` string-matching hack in `publish/run.py`).
  - Add eager per-adapter version consistency checking during capture in
    `runner/voice/run.py` (matching A/V `runner/__main__.py:146`).
- **Close remaining manifest parity gaps inside `verify_seed()`** (2026-12-29
  24-hour PR audit of `#273` and `#284`):
  - **Guard `#273`'s unconditional `decoded_sizes` check**: `verify_timeline()`
    must call `native_resolution()` unconditionally on every A/V seed (never
    gating it behind `"decoded_sizes" in manifest` or transport/component
    heuristics), and validate `decoded_sizes` format inside `verify_seed()`.
  - **A/V `runner/transport.py:verify()` parity**: validate `manifest["peer"]`
    (shared fields, `peer.versions`, `peer.synthetic`, P2P ICE mirroring),
    enforce exact `versions.keys()` matching declared role pins (rejecting
    unexpected extra keys, updating `publish/test_publish.py:626` if needed),
    and reject `"synthetic"` in `adapter.json` during diagnostic `--resume`
    `recheck()` (matching Voice).
  - **Voice `runner/voice/contract.py:verify_adapter()` bilateral parity**:
    validate `max_latency_ms`, `bitrate_bps`, `negotiated_codec`,
    `sample_rate_hz`, `channels`, `fallback`, and `renegotiated` on
    `data["agent"]` as well as caller `data`, so tampering agent fields fails
    at `--resume` and `publish`.
  - **Integrate `host.verify_log()`** (now on `main` via PR `#274`) directly
    inside `verify_seed()` for both suites.
- **Update synthetic generators and tests**:
  - Update `publish/synthetic.py` (preserving `#273`'s `merge()` construction)
    and `publish/synthetic_voice.py` to produce complete, internally consistent
    `presentation.json`, `receiver.presentation`, `timeline.jsonl` matching
    `report.json`, `wire_bytes_series.jsonl` matching `backend.json["veth"]`,
    and matching `tts_handoff_ms` timestamps.
  - Add negative tests in `runner/test_runner.py`, `runner/test_voice.py`, and
    `publish/test_publish.py` proving bad `presentation.json` delays, early/stalled
    `tts_handoff_ms`, malformed or mismatched `wire_bytes_series.jsonl`,
    mismatched `timeline.jsonl` / `report.json`, tampered A/V `peer` or extra
    `versions` keys, tampered Voice `agent.*` fields, and mid-run Voice version
    drift all fail across capture, `--resume`, and `publish`.
  - Run `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - freezes A/V verification and runner changes until Epoch 1 launches

## Hosts

- linux - A/V and Voice runner, grader, and publish test suites run on Linux
