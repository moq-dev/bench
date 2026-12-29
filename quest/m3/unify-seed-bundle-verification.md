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
- ✅ Keep this quest parallel with
  `/quest/m3/harden-upload-tarball-and-host-recheck.md` via `## Related`: if
  `host.verify_log()` already exists on `main`, invoke it inside `verify_seed()`;
  otherwise keep `verify_seed()` structured for it to plug straight in
  (rejected: chain with `## Required` and serialize two independent workstreams).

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
      `unreadable_frames` matches `report.json`, and `decoded_sizes` (when
      present, or unconditionally once `harden-av-manifest-contract` lands)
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
- **Update synthetic generators and tests**:
  - Update `publish/synthetic.py` and `publish/synthetic_voice.py` to produce
    complete, internally consistent `presentation.json`, `receiver.presentation`,
    `timeline.jsonl` matching `report.json`, `wire_bytes_series.jsonl` matching
    `backend.json["veth"]`, and matching `tts_handoff_ms` timestamps.
  - Add negative tests in `runner/test_runner.py`, `runner/test_voice.py`, and
    `publish/test_publish.py` proving bad `presentation.json` delays, early/stalled
    `tts_handoff_ms`, malformed or mismatched `wire_bytes_series.jsonl`,
    mismatched `timeline.jsonl` / `report.json`, and mid-run Voice version drift
    all fail across capture, `--resume`, and `publish`.
  - Run `just check` and `just ci`.

## Hosts

- linux - A/V and Voice runner, grader, and publish test suites run on Linux

## Related

- [Reject untrusted tarball links in upload and re-verify host.jsonl contention at publish](/quest/m3/harden-upload-tarball-and-host-recheck.md) - adds `host.verify_log()` and tarball/symlink safety alongside `verify_seed()`
- [Enforce per-role ownership, decoded_sizes, and latency bounds in A/V adapter.json](/quest/m3/harden-av-manifest-contract.md) - strengthens the A/V manifest checks invoked by `verify_seed()`
- [Require per-role component pins and bilateral runtime checks in Voice adapter.json](/quest/m3/harden-voice-manifest-contract.md) - strengthens the Voice manifest checks invoked by `verify_seed()`
