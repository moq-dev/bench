# [M] Publish full host, toolchain, corpus provenance and chart statistics

## Goal

Close every methodology-transparency and peer-review credibility gap across
`run.json`, `summary.json`, `results.md`, standalone `charts/*.svg`, and
`bench.moq.dev`: record full hardware/OS/kernel/TCP-CC host metadata (fixing
macOS and ARM64 Linux detection), surface grader/shaper toolchain versions and
pinned corpus/model SHA-256s at run level, report explicit sample counts (`n`
and partial `k/n`) and statistical interval disclosures in reports, standalone
SVGs, and site charts, and mark host changes in `Trends`.

## Plan

Verified transparency and credibility gaps on `main` (distinct from
[moq-dev/bench#209](https://github.com/moq-dev/bench/pull/209)'s per-adapter
Methodology Cards and cell repro receipts):

- **Sparse, non-portable `host` metadata (`publish/run.py:machine()`)**:
  `machine()` reads `/proc/cpuinfo`'s `model name` (crashing with
  `FileNotFoundError` during `publish preview` on macOS and degrading to bare
  `"aarch64"` on ARM64 Linux), reports logical `os.cpu_count()` as `cores`
  without physical vs logical or CPU-affinity counts, truncates `kernel` at
  `"-"`, and omits total RAM, virtualization/bare-metal status, OS/distro, CPU
  scaling governor, and `net.ipv4.tcp_congestion_control` (which directly
  governs `ws-opus` / `ws-pcm16` TCP behavior).
- **Missing harness toolchain and corpus/model provenance in `run.json`,
  `summary.json`, `results.md`, and `Method & data`**:
  `iproute2`/`tc`, `ffmpeg`/`libvmaf`, `visqol`, `onnxruntime`, `sherpa-onnx`,
  and locked `nixpkgs` rev are never recorded in `run.json` or `summary.json`.
  A/V fixture SHA-256s (`sintel-face.mkv`, `CA01_01.wav`) and `dnsmos_model_sha256`
  plus Voice's `corpus_manifest_sha256`, `asr_model_sha256`, `dnsmos_model_sha256`,
  `aecmos_model_sha256`, and `text_normalizer_version` are absent from run-level
  JSON and from `site/src/components/Method.astro` / `voice/Method.astro` (which
  currently does not display even `run.host`).
- **Missing sample count `n` and statistical/provenance labels in reports and
  standalone charts (`publish/report.py`, `site/`)**:
  - `summary.json` omits measured sample counts `n` (for both complete and
    partial-outage cells) alongside its existing `median`/`min`/`max`.
  - Standalone `charts/*.svg` (`publish/report.py:scatter()`, `timeline()`)
    omit `n=3` (and partial-outage `n=k/3`), omit host hardware/kernel, omit
    component versions/SHAs, omit epoch/schema, and do not clarify that bars
    span observed min–max across 3 deterministic seeds rather than a 95%
    confidence interval. On partial outages (`k < 3`), `scatter()` draws a
    medoid and range bar while its table prints `—` with no `n=k/3` label.
  - Site charts (`AvTradeoff.astro`, `Pareto.astro`, `Tradeoff.astro`,
    `Trends.astro`) and `Method.astro` never state the `n=3` min–max vs CI
    distinction or the ~1-in-10 disjoint-range caveat already documented in
    `publish/diff.py`, and `site/src/lib/trend.ts` / `trends.ts` marks adapter
    version transitions without marking `host` changes across runs.

Implementation steps:

1. **Expand cross-platform `host` and `toolchain` capture in `publish/run.py` and `publish/voice.py`**:
   - Keep existing `host` keys (`cpu`, `arch`, `cores`, `kernel`) as non-null
     required fields for backward compatibility with retained runs, fix macOS
     (`sysctl`) and ARM64 Linux (`lscpu` / `/sys/devices/system/cpu`) CPU model
     detection, and add validated fields with explicit nullability rules for
     VMs/containers that omit sysfs/topology data:
     - Required non-null: `logical_cores` (`int`), `available_cores` (`int`),
       `ram_gb` (`float | int`), `kernel_full` (`str`).
     - Explicitly nullable (`type | None`): `physical_cores` (`int | None`,
       since `psutil.cpu_count(logical=False)` can return `None` in VMs),
       `virtualization` (`str | None`), `os` (`str | None`), `cpu_governor`
       (`str | None`, absent on VMs without `cpufreq`), `tcp_cc` (`str | None`,
       from `/proc/sys/net/ipv4/tcp_congestion_control`).
   - Record runtime-observed `toolchain` versions (`iproute2`, `ffmpeg`,
     `visqol`, `onnxruntime`, `sherpa_onnx` for Voice, and locked `nixpkgs`
     rev from `flake.lock`) in `publish check` output (`host.json`, run inside
     the full dev shell on the measuring host) and validate every key/nullable
     type safely in `handed_over()` without quoting untrusted input in errors.
   - Add run-level `provenance` to `run.json` (and `summary.json`):
     - A/V: verify `dnsmos_model_sha256` against every seed's `report.json`,
       and read pinned `video_asset_sha256` and `speech_asset_sha256` from
       `grader/stamp.py` at the **measured commit** (`git show <commit>:grader/stamp.py`
       or recorded during `publish check` at the measured commit, never copied
       silently from a newer upload checkout's constants — unless the
       maintainer chooses the per-seed `report.json` option below).
     - Voice: `corpus_manifest_sha256`, `asr_model_sha256`,
       `dnsmos_model_sha256`, `aecmos_model_sha256`, `text_normalizer_version`
       (all verified identical across every seed's `report.json`).

2. **Report explicit sample counts `n` while keeping all-or-nothing null summaries**:
   - Keep `runner/bundle.py:summarize()` returning `None` whenever any seed is
     missing (`AGENTS.md` Rule 5), and expose measured sample counts (`n` for
     complete summaries and `n=k/N` for partial-outage metrics) in
     `summary.json`, `results.md`, and SVG charts so partial-outage cells never
     pair a plotted medoid with an unexplained `—`.
   - Keep `summary.json` compact within its 20 KB static report budget
     (`median`, `min`, `max`, `n`, plus run-level `toolchain`/`provenance` and
     concise `host`; omit redundant `iqr` from `summary.json` since `n=3`
     median + min–max already captures the full 3-seed distribution, while
     keeping `iqr` in `run.json` and `Seeds.astro`).

3. **Embed self-contained provenance and statistical clarity in standalone SVGs (`publish/report.py`)**:
   - Update `publish/report.py:svg()`, `scatter()`, and `timeline()` to render
     a compact provenance footer containing: epoch & schema version, sample
     count (`n=3 deterministic seeds · bars = observed min–max, not 95% CI`),
     host summary (`cpu`, physical/logical cores, `kernel`, `tcp_cc` for Voice),
     and pinned component versions/short SHAs for the plotted stacks.
   - On `scatter()` rows with partial outages (`0 < len(complete) < len(points)`),
     explicitly annotate `n=k/N` beside the stack name and table entry so the
     chart and table never contradict each other.

4. **Surface host/toolchain/provenance and statistical disclosures across `site/`**:
   - Treat new `host.*`, `toolchain`, and `provenance` fields as optional in
     `site/src/lib/data.ts` so retained historical runs stay readable, while
     requiring them for newly generated runs in `publish/test_publish.py`.
   - Render a "Measurement host, toolchain & corpus pins" section on
     `site/src/components/Method.astro` and `site/src/components/voice/Method.astro`,
     including the `n=3` min–max/IQR vs confidence-interval explanation and
     random-disjoint-range caveat.
   - Add explicit `n=<seeds>` and `min–max range (not 95% CI)` captions/legends
     to `AvTradeoff.astro`, `Pareto.astro`, `Tradeoff.astro`, and `Trends.astro`.
   - Extend `site/src/lib/trend.ts` and `site/src/scripts/trends.ts` to detect
     and mark `host` changes (CPU, cores, kernel, virtualization, `tcp_cc`)
     between consecutive runs alongside adapter version transitions.

5. **Verify**:
   - Update `publish/synthetic.py` and `publish/synthetic_voice.py` with the
     new host, toolchain, and provenance fields.
   - Add tests in `publish/test_publish.py` (cross-platform `machine()`,
     VM-style null `cpu_governor`/`physical_cores` handling in `machine()` and
     `handed_over()`, measured-commit A/V asset pin lookup, `n`/provenance in
     `summary.json` and `results.md` within the 20 KB cap, SVG footer
     provenance and partial-outage `n=k/3` labels) and `site/test/` (Method
     host/toolchain rendering, retained-run backward compatibility, and `Trends`
     host-change markers).
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: should this metadata and chart-provenance upgrade gate the first public A/V and Voice launches (2027-01-05) or land without blocking them?
  - Land before first publication when ready, without blocking launch on it (Recommended) - `run.json` additions (`host.*`, `toolchain`, `provenance`) and report/SVG metadata are additive and backward-compatible with retained runs, requiring no grader `SCHEMA_VERSION` or epoch bump.
  - Gate both first publications under `## Required` - guarantees the very first archived `run.json` and `charts/*.svg` on `bench.moq.dev` carry full hardware, TCP-CC, toolchain, and corpus provenance from day one.
- Maintainer: should A/V per-seed `report.json` also record `video_asset_sha256` and `speech_asset_sha256` (mirroring Voice's `corpus_manifest_sha256`, which would require a pre-lock A/V `SCHEMA_VERSION` bump), or record them at run level from the measured commit's `grader/stamp.py`?
  - Record at run level from the measured commit's `grader/stamp.py` only (Recommended) - avoids an A/V grader schema bump while guaranteeing `run.json`, `summary.json`, and `Method & data` carry the measured commit's exact fixture SHA-256s.
  - Also record in per-seed A/V `report.json` before epoch 1 locks - makes each standalone A/V `report.json` self-describing like Voice's, at the cost of coordinating a schema bump with [moq-dev/bench#184](https://github.com/moq-dev/bench/pull/184) and [moq-dev/bench#200](https://github.com/moq-dev/bench/pull/200).

## Related

- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - complements per-adapter Methodology Cards and repro receipts with run-level host/toolchain/corpus provenance
- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - ensures every plotted adapter reports complete client/server pins
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - publishes `run.json`, `summary.json`, `results.md`, and standalone SVGs
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - publishes Voice `run.json`, `summary.json`, `results.md`, and standalone SVGs
