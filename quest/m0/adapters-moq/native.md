# [S] MoQ Native Relay across ABR rendition switches

## Goal

The `moq-native-relay` row completes every scenario, dynamic steps included,
with the player's own ABR moving between renditions. `adapters/moq-native`
already runs both native rows. Direct passes, and Relay passes wherever playback
stays on one rendition (Clean and `low-bw`).

## Plan

- `moq play --output-video` in the pinned `moq` exits when ABR switches
  rendition. Relay `cellular-step` fails on it in every seed, in both directions.
- The upstream fix scales every picture onto one 1280x720 canvas and logs the
  size each was decoded at. `decoded()` in `adapters/moq-native/adapter.py`
  already reads both, so a scaled picture never counts as native 720p.
- Once both waits below clear, bump the `moq` input in `flake.nix`, and the
  matching `rev`s in `adapters/voice-moq-native/Cargo.toml`.
- Then delete the branch in `decoded()` for a player that logs no size, with its
  test, and the gap in `adapters/moq-native/README.md`.
- Add a live test that switches rendition, then verify Clean, `low-bw` and
  `cellular-step` on 3 seeds through `python3 -m runner`.
- An impaired sender may never send native 720p here. That is a result, not a
  failed run.
- Never classify a picture by the manifest's renditions, which can name one that
  showed nothing. Never pin one with `--video-name`: it turns the row's ABR off.

## Hosts

- linux - `m0` runner uses unprivileged two-netns `veth` + `tc netem`

## Waiting

- moq-dev/moq: [moq-dev/moq#13525](https://github.com/moq-dev/moq/pull/13525) lets `moq play --output-video` record across a rendition switch ([moq-dev/moq#13456](https://github.com/moq-dev/moq/issues/13456)). Check that it is merged. Its head `3405a1b` passed relay `cellular-step` captures in both directions with this adapter.
- moq-dev/moq: [moq-dev/moq#13472](https://github.com/moq-dev/moq/issues/13472) stops a direct JS reader hanging after its caller reconnects, which fails `voice-moq-js` on any newer pin. Check that the issue is closed and the fix is on `main`.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
- [MoQ JS Direct adapter](/quest/m0/adapters-moq/js-direct.md) - sibling quest split from `native-and-js-direct.md`
