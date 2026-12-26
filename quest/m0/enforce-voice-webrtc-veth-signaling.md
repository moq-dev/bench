# [S] Enforce WebRTC Voice signaling stays on the media veth

## Goal

Standardize runtime WebRTC Voice signaling endpoint observations across all
three WebRTC Voice adapters (`voice-webrtc-chrome`, `voice-webrtc-livekit`,
`voice-webrtc-pion`) and enforce in `runner/voice/contract.py` (which
`publish/voice.py` also runs before publication) that SDP/ICE signaling stays
on the impaired media veth — including across caller address rotation in
`nat-rebind` — without changing Voice report `schema_version` or affecting
non-WebRTC rows.

## Plan

Decided 2026-12-26 (maintainer, `/quest-import`):

- ✅ Plan an `[S]` quest gating the first `voice-epoch-1` publication (added to
  `Required` in `quest/m2/voice-harness/epoch-1-verify.md` and
  `quest/m2/voice-site-and-schedule.md`) that standardizes one live-socket
  signaling contract across all three WebRTC Voice adapters and enforces
  media-veth endpoints in `runner/voice/contract.py` and `publish/voice.py`
  (rejected: keep non-blocking for Voice publication; close #206 and rely on
  per-adapter live tests alone).

Background:

- Currently the three WebRTC Voice adapters emit incompatible ad-hoc signaling
  fields and `runner/voice/contract.py:44` (`verify_adapter`) performs no
  signaling validation:
  - `adapters/voice-webrtc-chrome/session.mjs:27-43,110` and
    `adapters/voice-webrtc-chrome/manifest.py:77` record `agent.signaling_peers`
    only on `POST /answer` and `POST /restart` (omitting `GET /offer` and caller
    observations).
  - `adapters/voice-webrtc-pion/main.go:205-213,283` records
    `agent.signaling_peers` on `POST /session` with no caller observation.
  - `adapters/voice-webrtc-livekit/session.mjs:176-180,219` records caller
    `signaling_hosts` from Playwright `websocket` URLs with no agent observation.

Implementation steps:

1. **Standardize live-socket `signaling` observations across all three WebRTC
   Voice adapters** (replacing the ad-hoc `signaling_peers` / `signaling_hosts`
   fields with one uniform `signaling` list of `{"local": "<ip>:<port>" | null,
   "remote": "<ip>:<port>"}` entries observed from live sockets at runtime,
   never hardcoded):
   - **`adapters/voice-webrtc-chrome/` (`session.mjs`, `manifest.py`)**:
     - On the caller (`exchange()`), record `local` (`localAddress:localPort`)
       and `remote` (`remoteAddress:remotePort`) from the live HTTP socket for
       every signaling exchange (`GET /offer`, `POST /answer`, `POST /restart`).
     - On the agent (`offer()` HTTP server), record `local` and `remote` from
       `request.socket` on `GET /offer`, `POST /answer`, and `POST /restart`
       into `agent.signaling`.
   - **`adapters/voice-webrtc-pion/` (`main.go`)**:
     - On the caller (`post()`), attach a standard `net/http/httptrace`
       `ClientTrace{GotConn: ...}` to capture `info.Conn.LocalAddr().String()`
       and `info.Conn.RemoteAddr().String()` on every `/session` call (initial
       setup and ICE restart).
     - On the agent (`sessionRoutes` `/session`), record the bound listener
       address (`local`) and `r.RemoteAddr` (`remote`) into `agent.signaling`.
   - **`adapters/voice-webrtc-livekit/` (`session.mjs`)**:
     - On the caller (`caller()`), record `{"local": null, "remote": new
       URL(socket.url()).host}` (`10.231.0.2:7880`) on Playwright
       `page.on('websocket')` once `framereceived` fires (`local: null` per
       `AGENTS.md` Rule 3 where browser WebSocket APIs do not expose the client
       ephemeral port).
     - Check whether `livekit-server`'s existing structured JSON debug logs
       (`server.logs`) already record the caller's WebSocket remote address on
       join/resume; if so, populate `agent.signaling` from those structured
       entries as well without adding a custom proxy or log-regex scraper
       (`AGENTS.md` Rule 8).

2. **Enforce media-veth signaling in `runner/voice/contract.py`,
   `runner/voice/run.py`, and `publish/voice.py`**:
   - Extend `verify_adapter()` in `runner/voice/contract.py` with
     `require_rebind: bool = False`, passed as `policy["kind"] == "nat-rebind"`
     from both `runner/voice/run.py:101` (`verify_call`) and
     `publish/voice.py:87` (`capture`).
   - For every `expected.transport == "webrtc-udp"` row, require:
     - Top-level caller `signaling` is a non-empty list of dicts where every
       `remote` passes `_endpoint()` with a valid port (`1..65535`) and matches
       `expected_remote`'s IP (`10.231.0.2` when `expected_remote` is supplied;
       P2P Chrome/Pion match `expected_remote` exactly, while SFU LiveKit uses
       its signaling port `7880` on the same media-veth IP `10.231.0.2`).
     - For `expected.topology == "p2p"` (Chrome and Pion), every caller
       `signaling` entry requires a valid caller-veth `local` endpoint
       (`10.231.0.1:<port>` or `10.231.0.3:<port>`), and `agent.signaling` is a
       non-empty list whose `local` matches `expected_remote` and whose
       `remote` endpoints stay on caller-veth IPs (`10.231.0.1` / `10.231.0.3`).
     - For `expected.topology == "sfu"` (LiveKit), caller `signaling` `local`
       is `null` or a valid caller-veth endpoint, and if `agent.signaling` is
       present every entry must also stay on the media veth.
     - When `require_rebind=True`, require post-rebind signaling on the media
       veth: for rows reporting caller-veth endpoints (`p2p`, or `sfu` when
       `agent.signaling` is present), both `netns.IMPAIRED_IP` (`10.231.0.1`)
       and `netns.REBOUND_IP` (`10.231.0.3`) must appear in order (preventing
       initial multi-request setups like Chrome's `/offer` + `/answer` from
       masking an off-veth `/restart`); for `sfu` without `agent.signaling`,
       require at least two caller WebSocket `signaling` entries on the media
       veth.

3. **Update synthetic fixtures and tests**:
   - Update `publish/synthetic_voice.py` (`manifest()`) to emit matching
     `signaling` (and `agent.signaling` for P2P rows, with `10.231.0.1` and
     `10.231.0.3` entries on `nat-rebind`) for `transport == "webrtc-udp"`.
   - Add unit tests in `runner/test_voice.py` covering valid media-veth
     signaling and failure cases (missing/empty `signaling`, `127.0.0.1` or
     non-veth IP, port out of range, missing `agent.signaling` on P2P, and
     missing `10.231.0.3` / reconnect signaling when `require_rebind=True`).
   - Add a `publish/test_publish.py` case verifying `publish check` voids a
     Voice bundle with missing or off-veth WebRTC signaling.
   - Update `adapters/voice-webrtc-chrome/test_adapter.py`,
     `adapters/voice-webrtc-livekit/test_live.py`, and
     `adapters/voice-webrtc-pion/test_live.py` to assert the standardized
     `signaling` observations across `clean`, `cold-connect-*`, and
     `nat-rebind`.
   - Voice report `schema_version` and published `run.json` stay unchanged.
   - Run `just check` and `just ci`.

## Hosts

- linux - live WebRTC Voice two-netns tests run on Linux

## Related

- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises enforced WebRTC signaling verification across all seeds
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on enforced signaling verification before `voice-epoch-1` locks
- [moq-dev/bench#188](https://github.com/moq-dev/bench/pull/188) - moved WebRTC Voice signaling onto the impaired veth and filed this verification follow-up

## Closes

- [moq-dev/bench#206](https://github.com/moq-dev/bench/issues/206)
