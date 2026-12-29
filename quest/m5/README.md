# m5: Voice Epoch 5 competing-TCP bufferbloat

## Goal

Extend the Voice AI benchmark suite (`bench.moq.dev/voice`) into Voice Epoch 5
(`profiles/voice-epoch-5/`) after staged Voice Epoch 4 cuts over, adding
competing-TCP bufferbloat scenarios (`caller-bloat` and `tts-bloat`) on the
shared `runner/netns.py` cross-traffic engine to contrast sustained 1.5 s
queueing bloat directly against Voice's 1.5 s hard blackouts across all 10
contenders and MoQ's 100 ms / 1 s / 5 s latency caps.

## Plan

Per `AGENTS.md` Rule 6, Voice Epochs 1–4 stay immutable and Voice Epoch 4 cuts
over undisturbed via
[Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md).
Voice Epoch 5 builds on both that cutover and the shared competing-TCP
cross-traffic core in
[Add shared runner-owned competing-TCP cross-traffic to runner/netns.py](/quest/m4/netns-competing-tcp-cross-traffic.md),
preserving media-only `>= 50%` anti-bypass byte floors, byte-bounded `tbf`
FIFO queues, zero adapter hacks, and neutral coverage-paired reporting.
