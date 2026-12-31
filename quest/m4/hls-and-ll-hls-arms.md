# [M] Add LL-HLS and classic HLS playback arms

## Goal

Add receiver-impaired Epoch 2 playback arms for LL-HLS (`hls-ll`, `hls.js` with
`lowLatencyMode: true` fed by `moq export hls --low-latency`) and classic HLS
(`hls-classic`, `hls.js` fed by `moq export hls`) over `tc netem` (`clean`,
`av-bloat`, `cellular-step`), pinned via Nix with H.264 + Opus CMAF parity,
shared Chromium capture, and kernel-verified TCP hop anti-bypass.

## Plan

Decided 2026-12-27 (maintainer, `/quest-import` for
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)):

- ✅ Split the LL-HLS and classic HLS playback arms into one focused `[M]`
  quest in `quest/m4/`, gated on the staged Epoch 2 playback plumbing,
  sharing one `hls.js` + `moq export hls` adapter core parameterized only by
  stock LL-HLS vs. classic HLS mode (rejected: add to Epoch 1; build bespoke
  HLS packaging or separate duplicate adapters).

Implementation steps:

- **Pin `hls.js` offline via Nix** (`flake.nix`, `quest.toml`):
  - Add a fixed-output Nix derivation pinning `hls.js` (matching the pattern in
    `adapters/webrtc-livekit-sfu/client.nix` with `package.json` + `bun.lock` +
    `outputHash`) and expose it in `flake.nix` (e.g. `BENCH_HLS_JS`; reuse the
    same Nix package if
    Add static consumer JS bundle-size comparison
    already added it). Add its lock/Nix files to `[repo].shell` in `quest.toml`.
- **Register `hls-ll` and `hls-classic` rows in the staged Epoch 2 matrix** in
  `runner/matrix.py`, `publish/catalog.json`, and `publish/synthetic.py`,
  leaving the active Epoch 1 default matrix unchanged until cutover:
  - Transports `"ll-hls-tcp"` and `"hls-tcp"`, receiver-only playback topology,
    components `("moq", "moq-relay", "hls.js", "chromium")`, browser
    presentation, scoped to `clean`, `av-bloat`, and `cellular-step` in
    receiver mode (`mode = "receiver"`).
  - Report `applied_min_ms: null` and `applied_max_ms: null` for any latency
    bound `hls.js` does not genuinely enforce (`AGENTS.md` Rule 3).
  - If live `hls-classic` runs show that `profiles/epoch-2/`'s `warmup_s`,
    `duration_s`, or drain limits need uniform adjustment before Epoch 2 locks,
    update `profiles/epoch-2/` in place here (never altering `profiles/epoch-1/`
    or weakening `AGENTS.md` Rule 4 Clean gates).
- **Wire the stock `moq-relay` → `moq export hls` → Chromium `hls.js` pipeline**
  (`AGENTS.md` Rules 1, 8):
  - In the `peer` namespace, publish the identical 3-rung H.264 (`low`, `mid`,
    `high` up to 1280×720) + Opus broadcast into the pinned `moq-relay` and
    serve CMAF HLS from the already-pinned `BENCH_MOQ_NATIVE` `moq` binary via
    `moq export hls` (classic) and `moq export hls --low-latency` (LL-HLS)
    listening on `10.231.0.2:<port>` across the veth.
  - Upstream `moq-hls` already exports H.264 + Opus in CMAF fMP4
    (`CODECS="avc1.42c01f,opus"` in `rs/moq-hls/src/export/master.rs`). Verify
    stock `moq export hls --help` for HTTP serving, peer-socket reporting, and
    served payload byte counters; if stock `moq export hls` lacks built-in HTTP
    LL-HLS blocking-reload serving or peer/egress telemetry, file and land that
    capability upstream in `moq-dev/moq` rather than building a custom HLS
    origin server in `bench`.
  - In the `impaired` namespace, run stock `hls.js` in Chromium with
    `lowLatencyMode: true` for `hls-ll` and `lowLatencyMode: false` (stock
    defaults) for `hls-classic`. Never add bespoke ABR overrides, custom frame
    droppers, or pacing hacks (`AGENTS.md` Rule 1).
- **Capture, codec parity, and upstream edge-case checks** (`AGENTS.md` Rules
  1–4):
  - Capture decoded video frames and speaker audio through the shared
    `adapters/chromium/` capture harness (capturing each displayed frame via
    `requestVideoFrameCallback` + `VideoFrame` / shared canvas-or-video capture
    and tapping audio via `MediaElementAudioSourceNode` → `tapSpeaker`
    AudioWorklet on the reference 60 Hz / 30 ms device).
  - **Verify live Chromium MSE H.264 + Opus CMAF playback**: inspect the
    negotiated tracks/codecs at runtime and **fail loud** if Chromium MSE
    rejects Opus-in-fMP4 or attempts any silent fallback to AAC (never transcode
    to AAC to work around it).
  - **Check the known upstream drain-tail edge case**: verify clean drain at
    clip end for `hls-ll` against the known upstream `moq-dev/moq`
    `hlsjs-ll-final-segment-freeze` issue
    (`quest/parked/hlsjs-ll-final-segment-freeze.md` in `moq-dev/moq`). Never
    hack around a freeze in the adapter; if reproduced, record the failure and
    file/update upstream in `moq-dev/moq`.
  - Populate runtime-observed `adapter.json`: `transport` (`ll-hls-tcp` or
    `hls-tcp`), `video_codec: "h264"`, `audio_codec: "opus"`, `h264_profile`,
    `encoder`/`decoder`, `ladder.catalog_renditions` parsed from the live HLS
    master playlist + `ladder.active_renditions` from the publisher, pinned
    `versions` (`moq`, `moq-relay`, `hls.js`, `chromium`), `encoded_bytes.down`
    from server egress bytes, and runner-observed TCP `hop` verification from
    `runner/flows.py`.
- **Tests & live verification**:
  - Add unit tests covering HLS master-playlist ladder parsing, codec parity
    rejection (e.g. AAC fallback rejection), and TCP hop verification, plus
    live Linux `tc netem` tests exercising `clean` (passing all Clean integrity
    gates) and an impaired receiver run (`av-bloat` or `cellular-step`) for
    both `hls-ll` and `hls-classic`.
  - Register adapter files and tests in `quest.toml` (`test_cache.py`) and run
    `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#15050](https://github.com/moq-dev/moq/issues/15050) (expose peer route and served-payload byte telemetry in `moq export hls` so `AGENTS.md` Rule 3 can populate `encoded_bytes.down` without forbidden Rule 8 workarounds) lands on `moq-dev/moq` `main`. Check: [moq-dev/moq#15050](https://github.com/moq-dev/moq/issues/15050) is closed on upstream `main` and `moq export hls --help` exposes peer/egress telemetry (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - two-netns netem capture, Chromium MSE playback, and TCP hop verification run on Linux

## Related

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228) - parent issue tracking Epoch 2 HLS, QMux WebSocket, and JS bundle-size additions
- [Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - end-to-end Epoch 2 rehearsal closing `#228`
