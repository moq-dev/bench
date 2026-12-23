# [XS] Verify complete Voice AI harness across all staged epochs

## Goal

Verify the complete staged Voice AI harness (`voice-epoch-1`, `voice-epoch-2`,
and `voice-epoch-3`) and every contender row end-to-end once all child harness
quests land, confirming immutable epoch separation, anti-bypass enforcement
across the uniform Linux `tc netem`/netns backend, Clean baseline gates, and
upstream issue tracking for any genuine transport gaps.

## Plan

Once all child quests in `quest/m2/voice-harness/` land, run a final
verification pass across the complete `voice-epoch-3` matrix through
`runner/voice/` and `grader/voice/`, confirming historical `voice-epoch-1` and
`voice-epoch-2` profiles remain immutable and reproducible, all-or-nothing
packaging succeeds with zero bypasses, and any genuine upstream `moq-dev/moq`
gaps are filed as issues rather than masked.

## Hosts

- linux - final verification exercises the uniform Linux `tc netem`/netns backend for UDP and TCP contenders

## Closes

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)
