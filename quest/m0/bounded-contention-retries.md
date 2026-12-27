# [S] Allow bounded, logged capture reruns strictly for ContendedHost voids

## Goal

Prevent a single transient host-contention blip from aborting a multi-hour full
A/V or Voice run by allowing up to 2 capture reruns per run strictly when
`runner/host.py` raises `ContendedHost`, while discarding voided captures,
never retrying adapter/transport/grader failures, and recording every voided
attempt transparently in `index.json`, `run.json`, and the site's Method & data
view.

## Plan

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Allow up to 2 logged reruns per full run strictly for `ContendedHost`
  voids, recording every voided attempt in `run.json` (rejected: keep the
  2026-12-24 zero-retries rule where one disturbed capture aborts a 6–7 h run).
  Anti-tamper forbids cherry-picking valid measurements, not transparently
  re-recording an invalidated capture whose host was disturbed.

Implementation steps:

1. **Bounded contention retry in `runner/batch.py`:** in `measure()`, catch
   `host.ContendedHost` around `record(cell, seed, work)` in non-diagnostic
   runs only. Delete the voided `work` directory, recreate it cleanly, append a
   structured record (`{"cell": str(cell.path), "seed": seed, "attempt": n,
   "reason": str(error), "timestamp_utc": ...}`) to a shared `contention_reruns`
   list, and retry up to `MAX_CONTENTION_RETRIES = 2` total across the entire
   run. Re-raise `ContendedHost` immediately on the 3rd contention void (or on
   the 1st in diagnostic mode, where `--resume` already handles reruns), and
   never catch or retry adapter crashes, transport/impairment violations,
   version drift, or grader/Clean gate errors.
2. **Persist in `index.json` and propagate to `run.json`:** include
   `contention_reruns` (always a list, `[]` when zero) in A/V `index.json`
   (`runner/bundle.py`, `runner/__main__.py`) and Voice `index.json`
   (`runner/voice/bundle.py`, `runner/voice/run.py`). Validate in
   `publish/run.py` and `publish/voice.py` (rejecting non-list values,
   malformed records, or `len(contention_reruns) > 2`), carry `contention_reruns`
   into `run.json`, and emit `contention_reruns: []` from `publish/synthetic.py`
   and `publish/synthetic_voice.py`.
3. **Surface provenance on the site:** accept and validate `contention_reruns`
   in `site/src/lib/data.ts` (bumping A/V and Voice `SCHEMA_VERSION` if needed
   per `AGENTS.md` Rule 6 so published `run.json` schemas stay strict), and
   display the count and voided `(cell, seed, reason)` entries in the Method &
   data run provenance section (`site/src/components/Method.astro` and
   `site/src/components/voice/Method.astro`) whenever non-empty.
4. **Update docs and tests:** update `runner/README.md` and `publish/README.md`
   to document the 2-rerun contention budget and transparency log. Add unit
   tests in `runner/test_batch.py`, `runner/test_runner.py`,
   `runner/test_voice.py`, `publish/test_publish.py`, and
   `site/test/data.test.ts` verifying: 1–2 `ContendedHost` voids retry and are
   logged, a 3rd aborts the run, diagnostic mode never retries, non-contention
   errors never retry, and `publish` rejects >2 reruns.
5. Run `just check` and `just ci`.

## Hosts

- linux - runner batch and netns tests run on Linux

## Related

- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m3/simplify-host-monitor.md) - further eliminates false schedstat contention voids on the dedicated VM
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - runs the full A/V matrix with bounded contention retries
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - runs the full Voice matrix with bounded contention retries
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises contention retry accounting on the measuring runner
