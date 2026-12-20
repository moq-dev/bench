# [XS] Verify upgraded m0 harness (netem, warmup, simulcast) end-to-end

## Goal

Verify the upgraded `m0` A/V benchmark harness end-to-end on Linux once all
child quests in this epic land, confirming that uniform warmup + steady-state
grading, first-class startup metrics, Linux two-netns `veth` + `tc netem`
anti-bypass enforcement, and centralized simulcast RID verification work
together cleanly across the landed `m0` adapters (`webrtc-pion-p2p` and
`webrtc-str0m-p2p`) with zero documentation or schema contradictions.

## Plan

Once all child quests in `quest/m0/netem-warmup/` land:

- Run live Linux diagnostic sweeps through `python3 -m runner` on both landed
  `m0` adapters (`webrtc-pion-p2p` and `webrtc-str0m-p2p`) covering `clean` and
  at least one stationary (`low-bw`) and one dynamic step (`cellular-step` or
  `bw-drop`) scenario across all 3 seeds:
  - Confirm `impairment.report.json` proves two-netns `veth` + `tc netem`
    directional byte floors (`>= 50%` of `encoded_bytes`), non-flushing
    anchored step transitions, and isolated netns endpoint addresses in
    `adapter.json`.
  - Confirm `report.json` emits `startup` (`warmup_s`, `time_to_first_frame_ms`,
    `time_to_720p_ms`, `time_to_first_audio_ms`), grades `video`/`audio`/
    `av_sync` strictly over the post-warmup steady-state window, passes all
    unchanged Clean quality/coverage/sync floors plus native 720p steady-state
    verification, tags `timeline.jsonl` rows with `phase`, and renders
    `comparison.mp4` with the phase overlay.
- Audit `AGENTS.md`, `runner/README.md` (including profile parity and
  post-publication epoch-lock wording), and `grader/README.md` to ensure no
  stale loopback `moq-shaper`, unseeded `netem`, or cold-start-only `m0`
  contract wording remains.
- Confirm `just ci` passes on the final head so the open browser adapter PRs
  ([moq-dev/bench#19](https://github.com/moq-dev/bench/pull/19),
  [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20),
  [moq-dev/bench#22](https://github.com/moq-dev/bench/pull/22),
  [moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24)) can rebase onto
  a single verified `m0` contract.

## Hosts

- linux - end-to-end verification exercises unprivileged two-netns `veth` + `tc netem`

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - MoQ adapters adopting the upgraded `m0` harness
- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - WebRTC adapters adopting the upgraded `m0` harness
