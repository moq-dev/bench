# [L] Add zero-human perceptual audio, artifact, and AECMOS-48k graders

## Goal

Extend the epoch-1 A/V and Voice graders, packager, and `bench.moq.dev` site
before first publication with deterministic, single-threaded, zero-human audio
quality metrics: pure-NumPy click/buzz detection, 4x-oversampled True Peak
(`dBTP`) and hard-clip counts, ITU-R BS.1770 integrated loudness (`LUFS`),
non-intrusive DNSMOS P.835 (`SIG`/`BAK`/`OVR`), and 48 kHz AECMOS (`Echo`/
`Degradation`) on AEC cells, verified by automated corpus calibration tests
without adding any new Clean-gate failure thresholds.

Non-goals: gating Clean baselines on DNSMOS, AECMOS, clicks, buzz, True Peak,
or LUFS before the `2027-01-05` launches; bundling non-commercial models
(NISQA) or heavy wav2vec2 models (SCOREQ); adding ESTOI; changing any adapter's
media pipeline; or blocking `epoch-1` / `voice-epoch-1` launches on upstream
`moq` `0.23`/`0.24` work.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan` with empirical ONNX spike on
pinned `voice-epoch-1` corpus):

- ✅ Include both pure-DSP artifact/clipping/loudness metrics (`clicks`,
  `buzz_ms`, `true_peak_dbtp`, `clipped_samples`, `loudness_lufs`) and compact,
  permissively licensed ONNX perceptual models: **DNSMOS P.835**
  (`sig_bak_ovr.onnx`, 1.16 MiB, CC BY 4.0) and **AECMOS-48k**
  (`Run_1668423760_Stage_0.onnx`, 2.68 MiB, MIT) (rejected: NISQA due to
  CC BY-NC-SA 4.0 non-commercial license; 378 MiB SCOREQ wav2vec2; ESTOI;
  skipping DNSMOS for MIT-only).
- ✅ Land these metrics non-gating in `epoch-1` and `voice-epoch-1` now with a
  pre-publication `SCHEMA_VERSION` bump (strictly `+1` over `main` at claim
  time, coordinating cleanly with
  [p99-recovery-and-link-series](/quest/m0/p99-recovery-and-link-series.md)),
  keeping Clean baseline gates untouched so nothing risks blocking launch
  (rejected: gating Clean on new perceptual/DSP thresholds; deferring all
  perceptual metrics to epoch 2).

### Empirical spike baseline (2026-12-25, `onnxruntime 1.27.1` from pinned `nixpkgs`, 1 thread)

- **DNSMOS P.835** (`downlink-reply-01`, 48 kHz -> 16 kHz): clean `3.69 / 4.13 / 3.44`
  (0 clicks, `-5.26 dBTP`); WSOLA `+/-10%` `3.68 / 4.11 / 3.42` and
  `3.73 / 4.16 / 3.50` (0 clicks, zero false penalty); 20 ms loss `Opus PLC`
  `3.25 OVR` (0 clicks) vs zero-filled holes `2.36 OVR` (`-0.89 MOS`, 34
  clicks); 100 ms loss `Opus PLC` `3.18 OVR` (0 clicks) vs zero holes `2.71 OVR`
  (19 clicks); `+6 dB` clipped speech barely moves DNSMOS (`3.36`) while True
  Peak catches `+0.08 dBTP` / 10 clipped samples (`+12 dB`: `+0.23 dBTP` /
  3,716 clipped samples). Single 9.01 s window forward pass takes ~0.78 s CPU.
- **AECMOS-48k** (`rir-small-room`, 80 ms delay, 0 dB ENR, double-talk): oracle
  `4.59 Echo / 4.37 Deg` (ERLE `57.3 dB`); linear AEC `3.53 / 3.97` (ERLE
  `26.0 dB`); **fake-ERLE 95% ducker** (identical ERLE `26.0 dB`) plunges to
  **`1.91 Echo / 2.89 Deg`**; uncancelled echo `1.42 / 4.56`.
- **Determinism & RAM**: both models are bit-exact deterministic across repeat
  runs with `intra_op_num_threads = 1`, `inter_op_num_threads = 1`,
  `ORT_SEQUENTIAL`; single-session RSS is ~150 MiB (well within `runner/batch.py`'s
  2 GiB/grader budget).

### Implementation steps

1. **Add `onnxruntime` to the Nix dev shell (`flake.nix`)**:
   - Add `ps.onnxruntime` to `devShells.default`'s `python3.withPackages` list
     in `flake.nix` (already cached on `cache.nixos.org` in pinned `nixpkgs`,
     no `flake.lock` bump needed; keep `devShells.publish` minimal without
     `onnxruntime`).

2. **Add shared pure-DSP & ONNX perceptual scorer (`grader/perceptual.py`)**:
   - **Pinned, hash-verified ONNX models** downloaded via `grader/stamp.py:fetch()`
     into `~/.cache/moq-bench/perceptual/` (same pattern as `grader/voice/model.py`):
     - `DNSMOS_MODEL`:
       - URL: `https://raw.githubusercontent.com/microsoft/DNS-Challenge/82f1b17e7776a43eee395d0f45bae8abb700ad00/DNSMOS/DNSMOS/sig_bak_ovr.onnx`
       - SHA-256: `269fbebdb513aa23cddfbb593542ecc540284a91849ac50516870e1ac78f6edd`
       - License/attribution: CC BY 4.0 (Microsoft DNS-Challenge); document in
         `grader/README.md` and metric descriptions.
     - `AECMOS_MODEL`:
       - URL: `https://raw.githubusercontent.com/microsoft/AEC-Challenge/7e07e700817c45c729566ebcb255a68faaf33e58/AECMOS/AECMOS_local/Run_1668423760_Stage_0.onnx`
       - SHA-256: `b57bc007046d7230008ad2b802cb378f998ff3d96be074389a4d07533b7d4aaf`
       - License: MIT (Microsoft AEC-Challenge).
   - **Deterministic ONNX Runtime helper**: configure `SessionOptions` with
     `intra_op_num_threads = 1`, `inter_op_num_threads = 1`,
     `execution_mode = ORT_SEQUENTIAL`, `CPUExecutionProvider` only, and
     `OMP_NUM_THREADS=1` / `MKL_NUM_THREADS=1`; cache loaded sessions per
     process and provide a pre-fetch entrypoint called before parallel worker
     pools (`runner/__main__.py`, `runner/voice/run.py`, `grader/voice/calibrate.py`).
   - **Pure-NumPy DSP metrics (48 kHz mono PCM16 input)**:
     - `clicks` (int) and `buzz_ms` (float): exact port of `moq`'s
       `test/audio-quality/clients/js/src/clicks.ts` (second-difference
       residual `x[n] - 2x[n-1] + x[n-2]`, 2 ms before/after guard-excluded
       window RMS with 16x ratio + `0.001` floor + 1 ms merge; plus 64x128-sample
       quantum-folded buzz detector).
     - `true_peak_dbtp` (float | None) and `clipped_samples` (int): 4x
       polyphase/FFT oversampled ITU-R BS.1770-4 True Peak in `dBTP` (`None`
       only for all-zero silent captures) plus exact count of raw PCM16 samples
       hitting digital rails (`abs(sample) >= 32767`).
     - `loudness_lufs` (float | None): ITU-R BS.1770-4 K-weighted integrated
       loudness (pre-filter shelving + RLB high-pass biquads, 400 ms blocks
       with 75% overlap, `-70 LUFS` absolute gate and `-10 LU` relative gate;
       `None` if no gated blocks).
   - **DNSMOS P.835 (`score_dnsmos(samples_48k, cache)`)**:
     - Anti-aliased pure-NumPy decimation 48 kHz -> 16 kHz `float32` (reusing
       the windowed-sinc resampler convention from `grader/voice/score.py`).
     - Windowing: return `None` triple when active speech is under 0.5 s. For
       clips shorter than `144,160` samples (`9.01 s`), pad/tile once to
       exactly `144,160` samples so scoring takes **1** forward pass (~0.78 s,
       not an 8-hop sliding loop); for clips longer than `9.01 s`, evaluate
       non-overlapping `9.01 s` windows (plus one end-anchored `9.01 s` window
       when trailing remainder `>= 1.0 s`) and average the polynomial-calibrated
       `[sig, bak, ovr]` scores (`[-0.08397278, 1.22083953, 0.00524390]` for
       SIG, `[-0.13166888, 1.60915514, -0.39604546]` for BAK,
       `[-0.06766283, 1.11546468, 0.04602535]` for OVR).
   - **AECMOS-48k (`score_aecmos(lpb_48k, mic_48k, enh_48k, cache)`)**:
     - Pure-NumPy STFT + 160-bin Slaney-normalized mel filterbank matching
       `AECMOS_local/aecmos.py` at pinned commit `7e07e700` (`sampling_rate = 48000`,
       `dft_size = 1536`, `n_fft = 1537`, `hop_length = 768`, `n_mels = 160`,
       zero `librosa`/`scipy`/`torch` dependencies), returning
       `{"aecmos_echo": float, "aecmos_deg": float}`.

3. **Pilot-safe, clock-jitter-safe signal boundaries & wiring into A/V and Voice graders**:
   - **Critical pilot-cancellation rule**: the 6 kchip/s `+/-400` alignment
     pilot switches every 8 samples (`0.0244` second difference, 24x above the
     click floor) and would cause false clicks and lower `dnsmos_bak` if left
     in, while subtracting the pilot before checking full-scale clipping could
     mask `+/-32767` rail hits. Therefore, across both suites:
     - Compute `true_peak_dbtp` and `clipped_samples` on the **raw** captured
       PCM (post-warmup for A/V).
     - Compute `clicks`, `buzz_ms`, `loudness_lufs`, and `dnsmos_{sig,bak,ovr}`
       on the **pilot-cancelled** captured PCM (`clean`) materialized through
       a `MAX_WAIT_MS`-coalescing playout helper (`materialize_playout(clean, clock)`).
   - **Critical capture-clock jitter rule (`MAX_WAIT_MS = 2 ms`)**: native rows
     like `adapters/voice-webrtc-pion/playout.go` start a new timestamp block
     whenever a packet arrives even 0.3 ms after the previous block ends,
     whereas Chromium rows smooth clocks in `adapters/chromium/audio.mjs`.
     Zero-filling sub-2 ms clock gaps with `_project_caller_grid` would inject
     14-sample synthetic holes into native rows and bias `clicks` and DNSMOS
     against them, violating `grader/audio.py:20` (`MAX_WAIT_MS = 2`,
     `unbroken()`). Therefore `materialize_playout(clean, clock)` concatenates
     consecutive capture blocks seamlessly whenever the inter-block wait is
     `< audio.MAX_WAIT_MS`, and inserts zero-filled silence **only** for real
     stalls `>= audio.MAX_WAIT_MS`.
   - **A/V (`grader/audio.py`, `grader/grade.py`, `grader/report.py`)**:
     - Cancel the 6 kchip/s pilot on matched post-warmup windows in
       `grader/audio.py` (sharing the cancellation helper with Voice so there
       is one implementation) and attach `clicks`, `buzz_ms`,
       `true_peak_dbtp`, `clipped_samples`, `loudness_lufs`, `dnsmos_sig`,
       `dnsmos_bak`, and `dnsmos_ovr` to `report["audio"]`, plus
       `dnsmos_model_sha256` provenance.
     - Bump `grader/report.py` `SCHEMA_VERSION` by `+1` over `main` (keeping
       prior versions in `SUPPORTED_SCHEMA_VERSIONS`), validate the new fields
       in `serialize()`, and add them to `runner/bundle.py` `METRICS["audio"]`.
     - Do **not** alter `runner/bundle.py:clean()` or `profiles/epoch-1/policy.toml [clean]`.
   - **Voice (`grader/voice/score.py`, `grader/voice/report.py`, `profiles/voice-epoch-1/policy.toml`)**:
     - Score `clicks`, `buzz_ms`, `true_peak_dbtp`, `clipped_samples`,
       `loudness_lufs`, `dnsmos_sig`, `dnsmos_bak`, and `dnsmos_ovr` on both
       `uplink` (using existing `details["clean"]` + raw `capture`) and
       `downlink` (using pilot-cancelled `speaker` + raw `speaker`).
     - In `scenario == "aec"`, call `score_aecmos(render_aligned, near_plus_echo, enh_mic, cache)`
       and attach `aecmos_echo` and `aecmos_deg` to `report["aec"]` (note:
       `render` and `enh` are already pilot-cancelled in `grader/voice/score.py:647-656`).
     - Record `dnsmos_model_sha256` (and `aecmos_model_sha256` when `aec` is
       present) in report provenance, bump `grader/voice/report.py`
       `SCHEMA_VERSION` + `profiles/voice-epoch-1/policy.toml` `schema_version`
       by `+1` over `main`, and validate the new fields in `validate()` while
       keeping `runner/voice/bundle.py:clean()` untouched.

4. **Update `publish/` and `site/`**:
   - Register all new neutral metrics (`objective` unset — no heat shading per
     `AGENTS.md` Rule 7, conditional MOS metrics paired with coverage and
     silence via `with`) in `publish/catalog.json` and `publish/voice.json`
     (with CC BY 4.0 attribution for Microsoft DNSMOS P.835 and MIT note for
     AECMOS-48k).
   - Update `publish/synthetic.py`, `publish/synthetic_voice.py`,
     `site/src/lib/data.ts` (`KNOWN` schema versions),
     `site/src/lib/readout.ts` (`dBTP` and `LUFS` 1-decimal formatting with
     signed `−`/`+` handling), `site/src/lib/views.ts` (`TABLES` Audio section),
     and `site/src/lib/voice/run.ts` (`TABLES` Caller, Agent, and Echo sections).

5. **Self-calibration & tests**:
   - Add fast offline unit tests in `grader/test_golden.py` and
     `grader/test_voice.py` covering click/buzz detection (clean sine/speech
     = 0 clicks, single step discontinuity = 1 click, 128-sample buzz =
     positive `buzz_ms`), 4x True Peak (catching inter-sample peak > 0 dBTP
     and `+6 dB` rail clipping), BS.1770 LUFS against a known `-23 LUFS`
     reference tone, pilot-cancellation non-interference, **jittered
     multi-block capture clocks** (proving inter-block waits `< MAX_WAIT_MS`,
     e.g. `0.3 ms` and `1.5 ms` as in `playout.go`, yield `clicks == 0` and
     unaffected DNSMOS while real `>= MAX_WAIT_MS` stalls register clicks and
     lower DNSMOS), and schema validation.
   - Extend `grader/voice/calibrate.py` (`grader/voice-calibrate --verify`)
     with automated perceptual assertions:
     - Clean + WSOLA `+/-10%` + a jittered multi-block clock (`0.3 ms` /
       `1.5 ms` waits below `MAX_WAIT_MS`) produce `clicks == 0`,
       `buzz_ms == 0`, `clipped_samples == 0`, and DNSMOS OVR within `0.15` of
       clean.
     - 20 ms loss with `concealed_opus` scores strictly higher `dnsmos_ovr`
       and strictly fewer `clicks` than zero-filled holes.
     - `+6 dB` clipped capture triggers `clipped_samples > 0` and
       `true_peak_dbtp > 0`.
     - Synthetic AEC fake-ERLE 95% ducker (matching linear AEC's ERLE) scores
       strictly lower `aecmos_deg` and `aecmos_echo` than linear AEC, and
       uncancelled echo drops `aecmos_echo` sharply below oracle.
     - Repeat runs produce byte-identical `report.json` across DNSMOS and
       AECMOS.
   - Update `publish/test_publish.py` and `site/test/`, and run `just check`
     and `just ci`.

## Hosts

- linux - `flake.nix` devShell, ONNX Runtime grading, and `just ci` run on Linux

## Related

- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - parallel pre-launch epoch-1 schema bump (coordinate `SCHEMA_VERSION` +1 on `main`)
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - parallel pre-launch epoch-1 metric addition
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this quest so epoch 1 locks with these metrics
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on this quest so `voice-epoch-1` locks with these metrics
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - gated on this quest so rehearsal exercises the final ONNX graders and schema before launch
- [Add post-launch conferencing AEC room stress suite](/quest/m3/conferencing-aec-stress-suite.md) - consumes AECMOS-48k and artifact metrics on harder conferencing rooms
