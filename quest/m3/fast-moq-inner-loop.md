# [S] Add a fast single-seed MoQ inner-loop benchmark

## Goal

Give `moq-dev/moq` engineers a fast (~5 min), strictly diagnostic, 1-seed
inner-loop benchmark (`just quick` / `python3 -m runner.quick`) across the five
highest-signal A/V and Voice scenarios so transport changes can be measured
locally in minutes instead of waiting on 6-hour monthly full-matrix runs.

## Plan

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Plan a non-blocking ~5 min single-seed MoQ inner-loop quest now targeting
  `cellular-step`, `av-bloat`, `blackout-1500-mid`, `tts-blackout-2000`, and
  `nat-rebind` (rejected: defer inner-loop tooling until after first
  publication). Non-blocking for the `2027-01-05` launches.

Implementation steps:

1. **Accept local `moq` flake overrides in diagnostic runs only:** when
   running under `nix develop --override-input moq path:../moq`, `flake.nix`
   stamps `BENCH_MOQ_REVISION` and `$BENCH_MOQ_NATIVE/revision` as `"unpinned"`
   (or a non-`flake.lock` commit SHA). Update `runner/transport.py` (A/V) and
   `runner/voice/contract.py` (Voice) so non-publishable diagnostic runs accept
   and record `versions.moq` / `versions.moq-relay` matching the active
   `BENCH_MOQ_REVISION` (including `"unpinned"`), while full runs (`diagnostic`
   unset) and `publish check` continue to require the exact `flake.lock`
   `MOQ_REV` and reject `"unpinned"`.
2. **Add `runner/quick.py` and `just quick` recipe:** expose
   `python3 -m runner.quick [OUTPUT]` (default `.tmp/quick`, wired to `just
   quick *args` in `justfile`) running deterministic seed 1 through the
   existing diagnostic `runner` and `runner.voice` entry points (never writing
   `index.json` and never relaxing Clean gates, netem enforcement, or
   `AGENTS.md` anti-tamper checks):
   - `--suite av|voice|all` (default `all`).
   - A/V set (`moq-native-direct`, optional `--baseline` adding
     `webrtc-chrome-p2p`, or explicit `--adapter`): `clean`, `cellular-step`,
     `av-bloat`.
   - Voice set (`moq-js-direct`, which builds directly from the flake's
     `BENCH_MOQ_SRC` so `--override-input moq path:../moq` takes effect
     immediately, optional `--baseline` adding `webrtc-chrome-tuned`, or
     explicit `--adapter`): `clean`, `blackout-1500-mid`, `tts-blackout-2000`,
     `nat-rebind`. Fail loud if the caller explicitly requests Voice
     `moq-native-direct` or `moq-native-relay` while
     `BENCH_MOQ_REVISION != MOQ_REV` (until
     [retire-voice-moq-native-crate.md](/quest/m3/retire-voice-moq-native-crate.md)
     replaces the standalone `Cargo.toml` pin with `BENCH_MOQ_NATIVE`), so a
     local `moq` override never silently compares identical pinned `Cargo.lock`
     builds.
   - Support `--resume` and `--keep-failed` forwarding to the underlying
     diagnostic runners.
3. **Concise terminal summary & local comparison:** after grading completes,
   print a compact paired-metrics table (always pairing quality with coverage
   and freezes/silence: VMAF + frames received + freeze % + p95 video delay +
   recovery for A/V; WER + speech coverage + EoT/trailing loss + reply coverage
   + TTFA + rebind words lost for Voice). Support `--compare <prev-dir>` to
   print metric deltas alongside a previous `quick` output directory (e.g.
   stock pinned `moq` vs `nix develop --override-input moq path:../moq`).
4. **Document and test:** document the `nix develop --override-input moq
   path:../moq --command just quick` inner loop in `README.md` and
   `runner/README.md`, add unit tests in `runner/test_runner.py` and
   `runner/test_voice.py` covering diagnostic local-`moq` revision acceptance
   vs full-run strict pin enforcement, fail-loud Voice native override guard,
   suite/scenario/adapter selection, paired summary rendering, and `--compare`
   diffs without requiring live captures, and run `just check` and `just ci`.

## Hosts

- linux - netem capture and grading run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - non-blocking for launch
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - non-blocking for launch
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - once landed, Voice `moq-native-direct` will also consume `BENCH_MOQ_NATIVE` directly under `--override-input moq`
