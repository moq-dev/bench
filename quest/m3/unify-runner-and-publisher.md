# [M] Unify shared A/V and Voice runner and publisher primitives

## Goal

Extract genuinely shared `tc netem` queue setup, namespace supervision, atomic
bundle fingerprinting/indexing, and publisher verification helpers across
`runner/`, `runner/voice/`, and `publish/` without changing any published
epoch-1 evidence schema.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Unify runner and publisher internals without altering published epoch-1
  evidence schemas (`impairment.report.json`, `backend.json`, `index.json`,
  `run.json`) so this work runs safely in parallel with or after the
  `2027-01-05` launches (rejected: drop `backend.json` pre-launch; keep
  `runner/` and `runner/voice/` completely separate).
- ✅ Keep suite-specific matrices (`runner/matrix.py`, `runner/voice/matrix.py`),
  Clean gates, `runner/simulcast.py`, and `runner/voice/contract.py` explicit
  and readable rather than forcing an over-abstracted generic validator.

Implementation steps:

- Move Voice's `tc netem` queue builder into `runner/netns.py` beside A/V's
  `impair()`, sharing option parsing/validation while keeping the exact `tc`
  command arguments generated for every A/V and Voice profile byte-identical
  (A/V `tbf` byte-bounded queues vs Voice `netem` packet-bounded queues) so no
  locked epoch-1 profile shifts behavior; add a unit test asserting identical
  `tc` arguments for both suites.
- Share the `unshare` process-group launch, `host.monitor()` invocation,
  read-only reference integrity (`ctime`) check, profile-immutability check,
  and step-schedule loop helpers between `runner/transport.py` and
  `runner/voice/{run,network}.py`.
- Deduplicate SHA-256 evidence `fingerprint()`, atomic staging/index generation,
  and `publish/{run,voice}.py` verification/description helpers (keeping
  `publish/run.py`'s `complete()` / `tabulate()` / `header()` shared).
- Consolidate duplicate test helpers across `runner/test_runner.py`,
  `runner/test_voice.py`, and `runner/test_voice_netem.py` without reducing
  anti-bypass test coverage.
- Run `just check` and `just ci`.

## Hosts

- linux - two-netns netem and Voice runner tests run on Linux
