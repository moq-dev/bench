# [M] Versioned spoken-form text normalization for Voice AI grading

## Goal

Replace the lowercase-only regex tokenizer in `grader/voice/score.py` with a
general, deterministic, versioned English spoken-form text normalizer applied
uniformly to reference transcripts, ASR hypotheses (including timestamped word
spans), and high-stakes entities, recording normalizer and ASR model provenance
in a bumped voice report schema without altering historical schema readers,
Clean floors, or corpus pins.

## Plan

[moq-dev/bench#26](https://github.com/moq-dev/bench/pull/26) showed that the
pinned `voice-epoch-1` manifest already ships spoken `normalized_transcript`
and spoken `entities`, while `grader/voice/score.py` reads only orthographic
`transcript` and runs `re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)?", text.lower())`.
As a result, exact Parakeet transcriptions failed Clean solely on orthographic
vs spoken formatting (`caller-turn-01` `"August 15, 1882"` scored 0% WER but
55.56% entity accuracy against spoken entities; `caller-turn-03` `"fourth"` vs
`"4th"` scored 4.55% WER; `caller-turn-04` `"Saint"` and spoken years vs
`"St."`, `"1519"`, `"1523"` scored 37.5% WER).

Decided 2026-12-19 (afk, `/quest-afk`):

- ✅ Canonicalize to general English spoken-word tokens via a pure-Python
  versioned module (`grader/voice/normalize.py`, `TEXT_NORMALIZER_VERSION = 1`),
  preferring `normalized_transcript` when present on a corpus asset while
  verifying equivalence with normalized `transcript` (rejected: digit-canonical
  normalization, which breaks the pinned manifest's split spoken entity tokens
  such as `["eighteen", "eighty", "two"]` and `["fifteen", "nineteen"]`;
  prompt-specific lookup tables or phonetic name equivalences).
- ✅ Increment `SCHEMA_VERSION` by 1 from `main` in `grader/voice/report.py`
  while retaining all prior versions in `SUPPORTED_SCHEMA_VERSIONS` and keeping
  `EPOCH = 1` (following [moq-dev/bench#17](https://github.com/moq-dev/bench/pull/17);
  rejected: bumping `EPOCH` to `2` before `voice-epoch-1` publishes, which
  collides with `0.23` barge-in's `voice-epoch-2`).

Implementation steps:

- **General versioned normalizer (`grader/voice/normalize.py`):**
  - Export `TEXT_NORMALIZER_VERSION = 1` and deterministic pure-Python
    normalization functions with zero external dependencies, zero reference
    leakage, and zero prompt-specific special cases:
    - Casefold, normalize Unicode quotes/apostrophes/dashes, split hyphenated
      compounds (`thirty-six` → `thirty six`), preserve intra-word apostrophes
      in contractions/possessives (`i'd`, `wouldn't`, `paul's`), and strip
      punctuation.
    - Verbalize general English ordinals (`1st` → `first`, `4th` → `fourth`,
      `15th` → `fifteenth`, `21st` → `twenty first`, etc.) and cardinals
      (`0`–`999,999+`).
    - Verbalize calendar month + day numbers (`<Month> <1..31>` → `<month>
      <spoken ordinal>`, e.g. `August 15` → `august fifteenth`, while keeping
      non-date numbers like `15 weeks` cardinal `fifteen weeks`).
    - Verbalize ungrouped four-digit years (`1100`–`2099` without thousands
      commas or currency prefixes, e.g. `1519` → `fifteen nineteen`, `1882` →
      `eighteen eighty two`, `1900` → `nineteen hundred`, `1905` → `nineteen oh
      five`, `2005` → `two thousand five`, `2026` → `twenty twenty six`, while
      keeping comma-grouped integers like `1,882` cardinal).
    - Expand standard English honorific/title abbreviations (`St.` before a
      proper name → `saint`, `St.` after a street name → `street`, `Mr.` →
      `mister`, `Mrs.` → `missus`, `Dr.` → `doctor`, `Prof.` → `professor`,
      `Jr.` → `junior`, `Sr.` → `senior`).
- **Uniform scoring & provenance (`grader/voice/score.py`, `grader/voice/report.py`):**
  - Route reference text (preferring `normalized_transcript` when present, else
    `transcript`), ASR hypothesis text, high-stakes entities (string and
    `{"text": ...}` forms, preserving contiguous multi-word matching), and
    `_render_evidence` entity HUD checkmarks through the shared normalizer.
  - Propagate onset timestamps on both sides of normalization:
    - In `_transcript_words()`, when a single ASR word expands into multiple
      spoken tokens (e.g. `"▁1882"` → `("eighteen", t)`, `("eighty", t)`,
      `("two", t)`), propagate that word's onset timestamp to every resulting
      token.
    - For reference `word_timestamps_ms` (consumed by `_word_times()`,
      `_rebind_scores()`, and `_double_talk_text()`), accept timestamps
      matching either the already-normalized token count or the raw reference
      word count: when aligned to raw reference words (e.g. one corpus
      timestamp on `"1882"`), normalize with per-word alignment in context
      and propagate each raw word's timestamp to all expanded spoken tokens
      (still failing loud on any mismatched count) so `_rebind_scores()`
      never falls back to estimated uniform times and `_double_talk_text()`
      never spuriously rejects expanded reference timestamps.
  - Preserve raw `reference` and raw `hypothesis` in `transcript.json` and
    `uplink.hypothesis` in `report.json` for auditability, and record
    `text_normalizer_version` and `asr_model_sha256` (from `grader/voice/model.py`)
    in `report.json` and `transcript.json`.
  - Bump `SCHEMA_VERSION` by 1 from `main` in `grader/voice/report.py`, require
    valid `text_normalizer_version` and `asr_model_sha256` on the new schema
    version, and keep all prior schema versions in `SUPPORTED_SCHEMA_VERSIONS`.
- **Unit & negative tests (`grader/test_voice.py`, `quest.toml` `pr` tier):**
  - Verify orthographic and spoken forms match identically across all
    date/ordinal/year/abbreviation patterns (including asserting that
    `normalize(transcript) == normalize(normalized_transcript)` on fixture
    shapes matching all pinned corpus prompts).
  - Add explicit **negative tests** proving genuinely wrong numbers, dates,
    ordinals, and years (`August 16, 1882`, `August 15, 1883`, `5th of
    February`, `1529`, `twenty six hours`, `five weeks`) and genuinely wrong
    proper names (`Fan` vs `Van`, `Mercy` vs `Percy`, `Saul's` vs `Paul's`,
    `Burl` vs `Pearl`) always increase WER and fail entity accuracy.
  - Add context disambiguation tests (`15 weeks` vs `August 15`, `1,882` vs
    `1882`, `Pearl St.` vs `St. Paul's`), timestamped BPE word expansion and
    reference `word_timestamps_ms` expansion tests covering both
    `_rebind_scores()` and `_double_talk_text()` (plus negative tests for
    mismatched timestamp counts), and backward-compatibility tests for schema
    1 and 2 reports.

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - waits on this epic child before rerunning full corpus verification
