# m9: 1-to-many relay fan-out and scaling suite

## Goal

Measure MoQ's primary structural advantage beyond 1:1 calls (`VISION.md`
North-Star Bet #3): 1-to-many relay fan-out and server CPU, peak RSS, join
time, and tail-latency/freeze/VMAF scaling across `10 → 100 → 1,000`
heterogeneous viewers comparing `moq-relay` against WebRTC SFUs (LiveKit,
mediasoup), WHEP, LL-HLS, and classic HLS under deterministic Linux netns
impairments.

## Plan

Start with a concrete harness design spike proving deterministic Linux netns
fan-out and heterogeneous impairment isolation on one dedicated benchmark host
without violating `host.py` contention budgets (`AGENTS.md` Rules 2 & 5), then
split the settled contender rows, grader/resource contracts, and site views
into independently landable quests.
