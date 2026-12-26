# [S] Unify Python adapter CLI contracts, control IPC, and MoQ helper modules

## Goal

Eliminate duplicated Python CLI flag parsers, control-directory IPC loops,
48 kHz PCM resampling/WAV writers, and sideways `sys.path` reach-ins across
`adapters/` by consolidating shared A/V and Voice Python session helpers under
`adapters/` and promoting cross-row MoQ helpers into importable package modules
(alongside `adapters/moq_relay.py`), removing the `moq-js-direct` import
special case from `test_cache.py`.

## Plan

Verified Python adapter duplication on `main`:

- **Duplicated A/V CLI parser**: `adapters/moq-native/adapter.py` (`main()`)
  duplicates the exact 12-flag CLI parser, `args.sending` calculation, and
  role media-path validation already implemented in
  `adapters/chromium/browser.py` (`parse()`).
- **Incomplete `adapters/voice_session.py` adoption**: `voice-webrtc-chrome`,
  `voice-webrtc-livekit`, and `voice-webrtc-pion` all use
  `adapters/voice_session.py:configure()`, while `adapters/voice-moq-js/run`
  duplicates the 14-flag Voice CLI parser, `corpus.json` `asset()` lookup,
  `echo_gain()` computation, and `manifest_out` / `{role}.metadata.json`
  output.
- **Repeated control-directory IPC and audio resampling**: atomic JSON
  `publish()` and polling `await_file()` / completion markers are written
  separately in `adapters/moq-native/adapter.py`, `adapters/voice-moq-js/run`,
  `adapters/chromium/browser.py:leave()`, and `adapters/webrtc-livekit-sfu/run`.
  Likewise, 48 kHz mono `ffmpeg` PCM resampling + WAV + scaled timestamp output
  is duplicated in `adapters/chromium/browser.py:save()` and
  `adapters/voice-moq-js/run:caller()`.
- **Sideways cross-adapter `sys.path` imports**: `adapters/moq-js-direct/run`
  and `adapters/moq-js-relay/run` mutate `sys.path` to import sibling adapter
  directories (`moq-native`, `moq-js-relay`), which also forces a hardcoded
  `if path.parent.name == "moq-js-direct"` workaround in `test_cache.py`.

Implementation steps:

1. **Create `adapters/session.py` for shared Python adapter contracts and IPC**:
   - Export `parse_av(description, *, adapters=None)` (shared by
     `adapters/chromium/browser.py` and `adapters/moq-native/adapter.py`).
   - Export atomic `publish(path, value)`, `await_file(path, *, process=None,
     deadline_s=None)`, and `barrier(control_dir, name, is_signaler)` replacing
     the separate copies in `adapters/moq-native/adapter.py`,
     `adapters/voice-moq-js/run`, `adapters/chromium/browser.py:leave()`, and
     `adapters/webrtc-livekit-sfu/run`.
   - Export `save_pcm_wav(pcm_path, wav_out, timestamps_out, log, rate=48_000)`
     (using `ffmpeg` pipe resampling when `rate != 48_000` and scaling block
     sample offsets identically), shared by `adapters/chromium/browser.py:save()`
     and `adapters/voice-moq-js/run:caller()`.

2. **Adopt `adapters/voice_session.py:configure()` in `adapters/voice-moq-js/run`**:
   - Add an optional `write_impulse: bool = True` keyword parameter to
     `adapters/voice_session.py:configure()` and include `rir` path in the
     generated config whenever `call_mode == "aec"` so PulseAudio-room WebRTC
     rows keep writing `impulse.f32` while WebAudio-room `voice-moq-js` reuses
     the same CLI parsing, `corpus.json` resolution, and `echo_gain()` math.
   - Migrate `adapters/voice-moq-js/run` onto `voice_session.configure()` and
     `adapters/session.py`, deleting its local CLI parser, `asset()`,
     `publish()`, `await_file()`, and inline `ffmpeg` WAV writer.

3. **Promote shared MoQ Python helpers into importable `adapters/` modules**:
   - Extract the cross-row MoQ CLI/process/demand helpers (`Process`, `moq`,
     `listening`, `dialing`, `demand`, `verify_demand`, `watch_demand`,
     `session`, `hop`, `accept`, `send`, `play`, `start`, `report`, `sent`,
     `received`, `now`, `monotonic`) into `adapters/moq_cli.py` (alongside
     `adapters/moq_relay.py` from
     [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md))
     and the MoQ JS browser helpers into `adapters/moq_browser.py` (or
     `adapters/chromium/moq.py`).
   - Replace every sideways `sys.path` insertion in `adapters/moq-js-direct/run`,
     `adapters/moq-js-relay/run`, `adapters/moq-native/adapter.py`, and
     `adapters/voice-moq-js/run` with clean `adapters.*` imports from the repo
     root.
   - Remove the `moq-js-direct` special-case import branch from `test_cache.py`
     and update `quest.toml` path scopes for `moq-native`, `moq-js-relay`,
     `voice-moq-js`, and `build-live`.

4. **Verify**:
   - Add unit tests covering `adapters/session.py` (`parse_av`, atomic
     `publish`/`await_file`, `save_pcm_wav` at 48 kHz and 44.1 kHz) and
     `voice_session.configure(write_impulse=False)`.
   - Confirm `test_cache.py`, `just check`, and `just ci` pass with zero
     behavioral or manifest changes across all MoQ and WebRTC rows.

## Hosts

- linux - adapter and two-netns live tests run on Linux

## Related

- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - introduces `adapters/moq_relay.py` alongside `adapters/moq_cli.py`
- [Unify browser Voice session driver, audio track worker, and LiveKit launcher](/quest/m3/unify-voice-browser-and-livekit-plumbing.md) - pairs Python launcher simplification with Chromium `driveVoice()` and `livekit.mjs`
- [Take MoQ publish origin from the publisher's actual start instant](/quest/m0/moq-publish-origin.md) - updates `start()` shared by `moq-native` and `moq-js-direct`
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - will later reuse `adapters/moq_cli.py` and `adapters/voice_session.py` for Voice native rows
