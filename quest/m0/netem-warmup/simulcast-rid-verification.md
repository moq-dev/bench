# [S] Anti-tamper verification for negotiated-but-inactive simulcast RIDs

## Goal

Define and enforce a centralized, anti-tamper-compliant runtime verification
rule in `runner/` for WebRTC SFU simulcast RIDs (and MoQ relay ABR ladders) so
legitimate top-down layer dormancy under constrained uplink bandwidth (e.g.
`700 kbps` `low-bw` and `cellular-deep` in
[moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) and
[moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24)) passes without
accepting silent single-layer fallback, disabled encodings, or broken simulcast
negotiation.

## Plan

Live diagnostics in [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20)
(`webrtc-livekit-sfu`) and
[moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24)
(`webrtc-mediasoup-sfu`) exposed an inconsistent ad hoc check across SFU
adapters:

- On stock `700 kbps` `low-bw` and `cellular-deep` shaped uplinks, Chromium
  negotiates 3 H.264 simulcast RIDs (`q`/`h`/`f` or `r0`/`r1`/`r2`), transmits
  the lower 2 rungs under continuous `qualityLimitationReason: "bandwidth"`,
  and legitimately leaves the top 720p rung at `0` frames / `0` bytes.
- LiveKit rejected every `low-bw` sender seed because its adapter required
  `framesSent > 0` on all 3 RIDs; mediasoup skipped zero-frame sender streams
  with only `active.length > 0`, which is too permissive to catch silent
  single-layer fallback or `active: false` misconfiguration.

Decided 2026-12-20 (afk, `/quest-afk`, held for `/quest-back`):

- ✅ Enforce SFU simulcast and relay ABR ladder verification centrally in a
  dedicated module (`runner/simulcast.py`, called from `runner/transport.py`)
  rather than ad hoc per adapter:
  - Require all 3 RIDs to actively transmit on `clean` and on impaired
    `mode == "receiver"` (where the sender↔SFU uplink is unimpaired).
  - Permit dormant (`framesSent == 0 && bytesSent == 0`) top-rung RIDs **only**
    on impaired `mode == "sender"` runs when live runtime inspection proves:
    (1) all 3 distinct RIDs are negotiated as `video/h264` with `active: true`
    in `RTCRtpSender.getParameters().encodings`, active SDP
    (`a=simulcast` + `a=rid`), SFU producer state, and `outbound-rtp`;
    (2) at least 1 lower RID transmits `video/h264` with positive frames/bytes
    and a valid `encoderImplementation`;
    (3) dormancy is strictly monotonic top-down in the rung ladder; and
    (4) active sender video `outbound-rtp` streams report
    `qualityLimitationDurations.bandwidth > 0`
    (rejected: requiring `>= 2` transmitting RIDs, which can reject legitimate
    1-rung operation during `cellular-deep`'s 300 kbps trough; allowing
    dormant RIDs without bandwidth-limitation proof or monotonic ordering).

Implementation steps:

- **Document the runtime-observed ladder schema (`AGENTS.md` Rule 3,
  `runner/README.md`):**
  - For WebRTC SFU adapters (`topology == "sfu"`), require `adapter.json` to
    carry a runtime-observed `simulcast` object populated from live browser and
    SFU APIs (never constants):
    - `encodings`: live `RTCRtpSender.getParameters().encodings` entries
      (`rid`, `active`, `scale_resolution_down_by`), ordered strictly from
      lowest to highest rung (strictly descending `scale_resolution_down_by`,
      all `active === true`, 3 distinct non-empty RIDs).
    - `sdp_rids`: live negotiated send RIDs parsed from active
      `localDescription` / `remoteDescription` `a=simulcast:send` and
      `a=rid:<rid> send` lines, plus `sdp_video_codecs` proving only `h264`
      video media codecs were negotiated.
    - `sfu_rids`: live RIDs registered on the SFU's video producer/track
      object (matching `encodings` and `sdp_rids`).
    - `layers`: live `RTCPeerConnection.getStats()` `outbound-rtp` video
      records keyed/listed per `rid` with `rid`, `active`, `codec` (when
      populated; required when `frames_sent > 0`), `frames_sent`, `bytes_sent`,
      `frame_width`, `frame_height`, `encoder` (required when `frames_sent > 0`),
      `quality_limitation_reason`, and `quality_limitation_durations`
      (`bandwidth`, `cpu`, `none`, `other`).
  - For MoQ relay adapters (`topology == "relay"`), require a runtime-observed
    `ladder` object populated from the live published catalog and session stats:
    - `catalog_renditions`: live advertised H.264 video renditions (3 ascending
      resolutions reaching `1280x720`).
    - `active_renditions`: live renditions that actually transmitted frames/bytes
      during the run (requiring the `1280x720` rendition active on `clean`, and
      `>= 1` H.264 rendition active on impaired runs).
- **Implement centralized validation (`runner/simulcast.py`, wired from
  `runner/transport.py`):**
  - Keep the validator isolated in `runner/simulcast.py` (with a minimal call in
    `runner/transport.py` `verify()`) so it lands cleanly in parallel with
    other harness upgrades.
  - Validate `simulcast` whenever `row.topology == "sfu"`:
    - Verify exact 3-RID set agreement across `encodings`, `sdp_rids`,
      `sfu_rids`, and `layers`, with `active === true` on every `encoding` and
      `outbound-rtp` layer, strictly descending `scale_resolution_down_by`, and
      only `video/h264` negotiated in SDP (and in `layer.codec` whenever
      populated).
    - On `cell.scenario == "clean"` or `cell.mode == "receiver"`: require ALL 3
      layers to have `frames_sent > 0`, `bytes_sent > 0`, consistent non-empty
      `encoder`, `codec == "video/h264"`, and ascending observed frame heights
      reaching `720`.
    - On `cell.scenario != "clean"` and `cell.mode == "sender"`:
      - Require `>= 1` transmitting layer (`frames_sent > 0`, `bytes_sent > 0`,
        `codec == "video/h264"`, consistent non-empty `encoder`).
      - Reject half-empty states (`frames_sent > 0` with `bytes_sent == 0`, or
        vice versa).
      - If any layer is dormant (`frames_sent == 0 and bytes_sent == 0`):
        - Require strict top-down monotonicity (every dormant layer sits at a
          strictly higher rung index than every transmitting layer).
        - Require `quality_limitation_durations["bandwidth"] > 0` on at least
          one transmitting layer (proving Chromium GCC actually hit bandwidth
          limitation rather than dropping a rung due to misconfiguration).
  - Validate `ladder` whenever `row.topology == "relay"` (`moq-js-relay`,
    `moq-native-relay`).
- **Unit & negative tests (`runner/test_simulcast.py`, registered in
  `quest.toml` `pr` tier):**
  - Positive tests: 3-of-3 transmitting on `clean` and impaired `mode=receiver`;
    2-of-3 (`q`+`h` active, `f` negotiated + `active: true` + dormant under
    bandwidth limitation) and 1-of-3 (`q` active, `h`+`f` dormant under
    bandwidth limitation) on `low-bw` / `cellular-deep` `mode=sender`; valid
    MoQ relay 3-rung catalog ladder.
  - Negative tests: silent single-layer fallback (1 or 2 RIDs in SDP,
    `encodings`, `sfu_rids`, or `layers`); `active: false` on top RID in
    `encodings` or `outbound-rtp`; dormant RID on `clean` or impaired
    `mode=receiver`; non-monotonic dormancy (`q` dormant while `f` sends);
    dormant RID with `bandwidth == 0` limitation duration; non-H.264 codec in
    SDP or layer stats; inconsistent `encoderImplementation` across active
    rungs; missing or mismatched `sfu_rids`.

## Related

- [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) - LiveKit SFU adapter (`700 kbps` `low-bw` dormant `f` RID)
- [moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24) - mediasoup SFU adapter (`cellular-deep` dormant `r2` RID)
- [moq-dev/bench#19](https://github.com/moq-dev/bench/pull/19) - MoQ JS Relay adapter (3-rung on-demand H.264 catalog ladder)
