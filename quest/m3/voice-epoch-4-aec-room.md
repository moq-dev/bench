# [S] Voice Epoch 4: diagnose the LiveKit AEC gap

## Goal

Complete the remaining causal diagnosis for LiveKit's historical 107% WER and
0% entity result in issue [#250](https://github.com/moq-dev/bench/issues/250).
The staged Epoch 4 calibration is evidence of improvement, but it does not
explain the old Chrome-versus-LiveKit difference and must not be treated as a
diagnosis.

## Plan

Decided 2026-12-29 during review of the Epoch 4 room implementation.

Implementation steps:

- Reproduce the old and staged `aec` points with the same pinned Chromium,
  corpus, room, and runtime settings, retaining the raw `adapter.json`, room
  onset, SFU hand-off, and `voice-timeline.jsonl` evidence for each row.
- Compare the browser capture settings, acoustic onset, transport delivery,
  and AEC timeline segments to identify a causal LiveKit-specific divergence.
  If the evidence cannot distinguish a stack cause from an external issue,
  record that bounded blocker and the measurements that rule out the tested
  alternatives instead of asserting a cause.
- Update the LiveKit README and Epoch 4 calibration evidence with the finding,
  and only remove this quest from the cutover `Required` list once the finding
  is recorded and independently checked.

## Hosts

- linux - LiveKit SFU, Chromium, PulseAudio room, and Voice timeline analysis

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) -
  blocks the Epoch 4 cutover until this diagnosis is complete
- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250) - historical
  LiveKit AEC failure
