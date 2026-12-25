# [M] Align server uplink ladder demand, CPU-only decode guard, and runtime codec metadata

## Goal

Remove hidden server-uplink and decoder asymmetries across A/V and Voice rows by
giving MoQ Relay rows peer-side `low`/`mid` demand in `sender` mode, enforcing
CPU-only video decoding across all A/V rows, and reporting runtime-observable
codec configuration (`h264_profile`, `audio_bitrate_bps`, `opus_mode`) in
`adapter.json` alongside an accurate LiveKit startup disclosure.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Add unimpaired peer-side `low`/`mid` dummy subscribers for MoQ Relay rows
  (`moq-native-relay`, `moq-js-relay`) in `sender` mode so all server rows
  (MoQ Relay, LiveKit with `dynacast: false`, mediasoup) upload all three rungs
  across the impaired uplink, and tighten `runner/simulcast.py:ladder()` in
  `sender` mode symmetrically with `simulcast()` (rejected: enable `dynacast`
  on LiveKit and relax `simulcast.py`; keep 1-rung MoQ vs 3-rung SFU with
  disclosure only).
- ✅ Enforce CPU-only video decoders in `runner/transport.py` by rejecting
  hardware decoder backend names, record only the runtime-observable codec
  fields stacks actually expose today (`h264_profile` and `audio_bitrate_bps`
  on A/V; `opus_mode` where exposed on A/V and Voice), defer unexposed
  `congestion_control`/`bitrate_mode`/`gop_s` placeholder fields until upstream
  surfaces exist, and disclose LiveKit SFU's post-RTP subscriber join timing in
  `publish/catalog.json` without modifying LiveKit's shipped flow (delegated
  maintainer decision; rejected: adding mostly-`null` `congestion_control`/
  `bitrate_mode`/`gop_s` fields before upstream exposes them; deferring all
  codec metadata). Upstream follow-ups filed non-blockingly at
  [moq-dev/moq#14151](https://github.com/moq-dev/moq/issues/14151) (`moq play --software`)
  and [moq-dev/moq#14152](https://github.com/moq-dev/moq/issues/14152) (live
  QUIC congestion-controller reporting).

Implementation steps:

1. **Peer-side `low`/`mid` demand for MoQ Relay `sender` mode**:
   - In `adapters/moq-native/adapter.py` and `adapters/moq-js-relay/run`, when
     running the peer role in `sender` mode, start two lightweight wire-only
     stock `moq` subscribers against `moq-relay` over peer loopback
     (`127.0.0.1:<quic-port>`), subscribing to the `low` and `mid` video
     renditions with audio disabled (`moq export h264 --video-name <rung> --audio off`
     with stdout discarded to `/dev/null`, using `low`/`mid` for
     `moq-native-relay` and `video/low`/`video/mid` for `moq-js-relay`).
   - Because the dummy subscribers live inside the peer namespace on loopback
     beside `moq-relay` and decode no pixels, zero dummy traffic crosses the
     impaired `veth` and decoder CPU overhead stays negligible; tear both down
     cleanly alongside `moq-relay` in `ExitStack` / `finally`.
   - Tighten `runner/simulcast.py:ladder()` in `sender` mode symmetrically with
     `simulcast()`: on `clean`, require all 3 catalog renditions (`low`, `mid`,
     `high`) to transmit bytes; on impaired `sender` cells, require at least
     the lowest rendition to transmit and reject any gap where an upper rung
     transmits while a lower rung is dormant. Keep `receiver` mode unchanged
     (on-demand downlink selection, requiring 720p active on `clean`).
   - Update the server-row note in `publish/catalog.json` to document that
     all server rows upload three rungs on `sender` mode while keeping
     downlink adaptation on `receiver` mode.

2. **Enforce CPU-only video encoder/decoder guard**:
   - In `runner/transport.py:verify()`, reject hardware encoder or decoder
     backend names (`vaapi`, `nvdec`, `v4l2`, `videotoolbox`, `mediacodec`,
     `d3d11`, `cuda`, matched case-insensitively as tokens/substrings) so a
     GPU-equipped host cannot silently pair hardware decode on `moq-native`
     against Chromium's `--disable-gpu` CPU decode.
   - Leave `moq play` invoking stock `moq` on CPU-only hosts until
     [moq-dev/moq#14151](https://github.com/moq-dev/moq/issues/14151) lands in
     the pinned flake input, at which point `--software` can be passed
     unconditionally.

3. **Runtime-observed codec metadata and LiveKit startup note**:
   - Populate only the codec configuration fields stacks genuinely expose at
     runtime in `adapter.json` (`AGENTS.md` Rule 3 — never hardcoded; defer
     `congestion_control`, `bitrate_mode`, and `gop_s` until upstream surfaces
     like [moq-dev/moq#14152](https://github.com/moq-dev/moq/issues/14152)
     exist):
     - A/V: `h264_profile` (parsed from live SDP `profile-level-id` or MoQ
       catalog `avc1.*`/`avc3.*` codec string), `audio_bitrate_bps` (live
       encoder/SDP/catalog bitrate), and `opus_mode` (`voip`/`audio` where
       runtime-observable, `null` only if a stack does not expose it).
     - Voice: `opus_mode` (where runtime-observable, `null` otherwise)
       alongside existing `bitrate_bps` and `sdp_features`.
   - Validate field types/allowed values in `runner/transport.py:verify()` and
     `runner/voice/contract.py:verify_adapter()`, propagate them through
     `publish/run.py`, `publish/voice.py`, `publish/synthetic.py`, and
     `publish/synthetic_voice.py` into `run.json` so Methodology Cards can
     display live stack configuration without hand-maintained prose.
   - Add a `publish/catalog.json` disclosure note explaining that LiveKit SFU's
     subscriber joins after the publisher has begun streaming (`startup.*`
     includes SFU track-subscription handoff rather than pre-connected idle
     reception), keeping LiveKit's shipped flow unaltered.

4. **Verify**:
   - Add unit tests in `runner/test_simulcast.py` (testing `sender` 3-rung
     clean requirement, impaired bottom-up contiguity, and `receiver` mode
     parity), `runner/test_runner.py` (testing hardware decoder rejection and
     runtime codec metadata validation), `runner/test_voice.py` (testing Voice
     `opus_mode` validation), `adapters/moq-native/test_adapter.py`,
     `adapters/moq-js-relay/test_evidence.py`, and `publish/test_publish.py`.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns runner and live MoQ relay adapter tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this server-uplink and decode parity work
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - gated on Voice `opus_mode` contract and packager metadata
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on Voice `opus_mode` contract and packager metadata
- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - consumes the new runtime-observed codec fields in Methodology Cards
- [Enforce WebRTC CPU-limitation gates and widen browser drain tail](/quest/m0/cpu-limitation-and-drain-hardening.md) - parallel pre-launch A/V encoder parity guard
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - accounts for peer-namespace processes during server runs
