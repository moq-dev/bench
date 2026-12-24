# [S] MoQ Native Relay across ABR rendition switches

## Goal

The `moq-native-relay` row completes every scenario, dynamic steps included,
with the player's own ABR moving between renditions. `adapters/moq-native`
already runs both native rows. Direct passes, and Relay passes wherever playback
stays on one rendition (Clean and `low-bw`).

## Plan

- `moq play --output-video` exits when ABR switches rendition, because a Y4M
  file holds one picture size. Relay `cellular-step` fails on it in every seed,
  in both directions.
- Once upstream scales onto one canvas and logs each picture's decoded size,
  bump the `moq` input in `flake.nix`, and the matching `rev`s in
  `adapters/voice-moq-native/Cargo.toml`.
- In `received()` of `adapters/moq-native/adapter.py`, take each frame's `width`
  and `height` in `timestamps.json`, and the `decoded_sizes` histogram, from the
  logged decoded size. The Y4M header would then report a scaled 180p picture as
  native 720p.
- Add a live test that switches rendition, then verify `cellular-step` in both
  directions on 3 seeds through `python3 -m runner`.
- Never pin a rendition with `--video-name`: it turns the row's ABR off.

## Hosts

- linux - `m0` runner uses unprivileged two-netns `veth` + `tc netem`

## Waiting

- moq-dev/moq: [moq-dev/moq#13456](https://github.com/moq-dev/moq/issues/13456) lets `moq play --output-video` record across a rendition switch. Check that the issue is closed and the fix is on `main`.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
- [MoQ JS Direct adapter](/quest/m0/adapters-moq/js-direct.md) - sibling quest split from `native-and-js-direct.md`
