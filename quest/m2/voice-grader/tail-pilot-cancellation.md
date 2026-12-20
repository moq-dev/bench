# [S] Align and pilot-cancel incomplete final 100 ms blocks without fabricating coverage

## Goal

Fix pilot alignment and cancellation in `grader/audio.py` and
`grader/voice/score.py` so voice references longer than a multiple of 100 ms
correlate and cancel every genuinely received 10 ms step in the final partial
block (eliminating the 60/70/80 ms pilot residuals on `caller-turn-01/03/04` and
90/10 ms tails on `downlink-reply-01/02`) without fabricating coverage or
altering `m0` A/V conferencing scores, backed by independent cancellation and
anti-fabrication proofs.

## Plan

[moq-dev/bench#26](https://github.com/moq-dev/bench/pull/26#issuecomment-7880013838)
measured that the residual at the ends of `caller-turn-01` (6460 ms),
`caller-turn-03` (7970 ms), and `caller-turn-04` (6080 ms) matches the ±400
timing pilot sample-for-sample over the final 60, 70, and 80 ms because
`score_uplink` truncates `reference` to `len(reference) // audio.BLOCK *
audio.BLOCK` (`grader/voice/score.py:363`). `score_downlink` (`score.py:416`)
truncates `downlink-reply-01` (8090 ms) and `downlink-reply-02` (8010 ms) the
same way, leaving 90 ms and 10 ms of uncancelled pilot on AEC render signals.

Decided 2026-12-19 (afk, `/quest-afk`):

- ✅ Extend `audio.locate()` (`grader/audio.py`) to run 100 ms anchor search
  over whole 100 ms blocks (`range(0, len(reference) - BLOCK + 1, BLOCK)`) —
  which supplies the intact tail offset via `candidates[start + BLOCK]` —
  plus a bounded tail-offset search inside the final partial block so
  received steps shifted by a mid-tail gap still have candidate offsets
  without a later whole-block anchor, while matching every complete 10 ms
  step (`range(0, len(reference) - STEP + 1, STEP)`) using the existing
  normalized correlation and RMS checks
  (rejected: zero-padding references to 100 ms, which distorts coverage
  denominators; unconditionally subtracting the pilot past matched steps, which
  would inject `-pilot` artifacts into dropped/silent tails).
- ✅ Increment `SCHEMA_VERSION` by 1 from `main` in `grader/voice/report.py`
  (preserving all prior versions in `SUPPORTED_SCHEMA_VERSIONS`, `EPOCH = 1`)
  per Anti-Tamper Rule 6 because scoring complete 10 ms tail steps updates
  `audio_coverage_pct`, `speech_coverage_pct`, and `voice-timeline.jsonl`
  length on non-100ms-multiple voice clips while keeping `m0` whole-second
  `audio.measure()` output bit-identical.

Implementation steps:

- **Complete 10 ms tail alignment (`grader/audio.py`, `grader/voice/score.py`):**
  - Update `audio.locate()` so anchor correlation iterates only complete 100 ms
    blocks (`len(reference) >= BLOCK`), add a bounded tail-offset search for
    the trailing partial block (when `len(reference) % BLOCK >= STEP`) to
    supply shifted candidate offsets after a mid-tail deletion or jitter when
    no subsequent whole-block anchor exists, and run the DP path across all
    complete 10 ms steps (`len(reference) // STEP` steps). Each trailing 10 ms
    step must still pass the real PCM normalized correlation (`>= 0.5`), RMS
    floor (`>= 32`), monotonic non-overlap, and contiguous clock checks.
  - Remove the 100 ms block truncation in `score_uplink` (and `score_downlink`
    / AEC downlink cancellation), requiring `len(reference) >= audio.BLOCK` and
    scoring all complete 10 ms steps (`len(reference) // audio.STEP *
    audio.STEP`). Keep `m0`'s `audio.measure()` behavior bit-identical on
    whole-second `m0` fixtures (validate `len(reference) >= BLOCK and
    len(reference) % STEP == 0` in `audio.measure()` or align downlink tails
    through the same shared helper without changing `m0` golden scores).
  - For arbitrary synthetic inputs with a sub-10 ms stub (`len(reference) %
    STEP != 0`; none of the 11 pinned corpus WAVs have one), never fabricate a
    coverage tick; cancel a sub-10 ms stub only if the immediately preceding
    10 ms step matched and the stub matches the expected offset, never into
    silence.
  - Increment `SCHEMA_VERSION` by 1 from `main` in `grader/voice/report.py`
    while retaining all prior schema versions in `SUPPORTED_SCHEMA_VERSIONS`.
- **Independent cancellation & anti-fabrication proofs (`grader/test_voice.py`,
  `grader/test_golden.py`):**
  - **Positive cancellation proof**: on non-100ms-multiple stamped fixtures
    matching `6460`, `7970`, `6080`, `8090`, and `8010` ms (plus exact `6900`
    ms and arbitrary sub-10ms lengths):
    - For fixed-gain uplink cancellation (`fit_gain=False`), assert
      `details["clean"]` equals the original unstamped PCM sample-for-sample
      (accounting only for ±32767 int16 clipping if any) and independently
      verify near-zero normalized correlation with the known 6 kchip/s pilot
      across the final 60/70/80/90/10 ms tails.
    - For fitted-gain AEC cancellation (`fit_gain=True`, where `score.py:250`
      estimates least-squares gain including speech-onto-pilot projection),
      verify both exact known-gain pilot removal on a controlled fixture
      (pilot-only or pilot-orthogonal tail) and agreement with an independently
      computed least-squares projection (zero residual pilot projection across
      the final partial block) on general speech fixtures.
  - **Negative anti-fabrication proof**: zero out, truncate, or replace the
    final 60/70/80 ms of the capture (including cases with active speech in the
    tail) and assert that (1) trailing 10 ms ticks report `latency_ms = None`,
    (2) `audio_coverage_pct` (and `speech_coverage_pct` when active speech is
    dropped) strictly drops, and (3) `_cancel_matches()` leaves missing/silent
    tail samples untouched (zero `-pilot` artifact injected).
  - **Tail-gap shift recovery proof**: delete a 10 ms interval inside the
    final partial block (e.g. a 10 ms gap at 110 ms in a 190 ms fixture or
    mid-tail in a 6460 ms fixture) and assert that the deleted step reports
    `latency_ms = None` while genuinely received trailing steps at the
    shifted offset still match and pilot-cancel cleanly.
  - Confirm `grader.test_golden` (`m0`) stays 100% unchanged and passing.

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - waits on this epic child before rerunning full corpus verification
