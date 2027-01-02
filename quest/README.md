# moq-dev/bench questline

## Goal

Organize `moq-dev/bench` work into ordered milestones so the black-box media
stamper/grader, dual 1:1 Linux `tc netem` orchestrator, MoQ & WebRTC adapters,
public `bench.moq.dev` index, Voice AI shootout (`bench.moq.dev/voice`),
continuous upstream tracking, fan-out scaling, and multi-content/trace epochs
can be built and verified in parallel without weakening benchmark integrity.

## Plan

- [m0](/quest/m0/README.md): core black-box media stamper & perceptual grader,
  anti-tamper dual 1:1 orchestrator, and all v1 MoQ and WebRTC adapters
  (complete).
- [m1](/quest/m1/README.md): public interactive index site (`bench.moq.dev`),
  R2 artifact publishing, and weekly scheduled runs (complete).
- [m2](/quest/m2/README.md): Voice AI black-box corpus & offline ASR/TTS/AEC
  graders, self-contained Voice contender harness, and the
  `bench.moq.dev/voice` shootout view (complete).
- [m3](/quest/m3/README.md): Voice Epoch 4 cutover, Epoch 3 compat pruning,
  adapter/runner/publisher integrity hardening, `#355` Clean-gate failure
  forensics, and 10-minute merge-gate tiering (diff-scoped `just ci`, decoupled
  cache scopes, trimmed PR proofs/netns splits, and async `nightly` /
  `release-gate` live matrices).
- [m4](/quest/m4/README.md): A/V Epoch 2 (**scope frozen**) — *Tears of Steel*
  source clip (schema `16`), playback arms (MoQ JS QMux WebSocket, LL-HLS,
  classic HLS), static consumer JS bundle-size comparison, MoQ bounded
  auto-delay and `av-bloat` latency-budget sweeps, per-phase dynamic metrics,
  and shared competing-TCP bufferbloat (`tcp-bloat`).
- [m5](/quest/m5/README.md): hand-drawn site redesign — precomputed verified
  `traces.json` (retiring build-time HTTP scraping), plus carrying the look of
  the shipped splash, Video, and Voice pages into the scenario, cell, and
  comparator pages while coloring only objective delivery completeness and
  interruption.
- [m6](/quest/m6/README.md): Voice Epoch 5 — competing-TCP bufferbloat
  scenarios (`caller-bloat`, `tts-bloat`) contrasting sustained 1.5 s FIFO
  queue bloat against hard blackouts, plus Epoch 5 grader fixes.
- [m7](/quest/m7/README.md): continuous upstream feedback and regression
  bisection — nightly `just quick` upstream tracking against `moq-dev/moq`
  `main` and one-command deterministic `git bisect` tooling.
- [m8](/quest/m8/README.md): upstream `moq` `0.23.x` Rule 8 adapter
  retirements — remove `RUST_LOG` scraping, `Symbol.for("@moq/watch/rendered")`,
  the custom `voice-moq-js` WebCodecs/libav loop, and `adapters/voice-moq-native/`
  (dropping Cargo from `flake.nix`).
- [m9](/quest/m9/README.md): dedicated `public-bench` CI VM and
  release-rehearsal efficiency — push Nix devShell closures to binary cache and
  decouple suite release refs / routine non-cutover rehearsals.

Longer-term North-Star bets (1-to-many fan-out scaling, A/V Epoch 3
multi-content/trace/WHEP, and Voice Epoch 6 multi-speaker/Wasm AEC/STFU)
remain in `VISION.md` and will be planned into quests once preceding epochs
and upstream prerequisites land; any future native Rattle `moq` flake cutover
will be planned once upstream `moq` ships non-Cargo packages.
