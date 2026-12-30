// What the published Voice data is, for the data page and llms.txt.

import type { Docs } from "@/lib/files";

export const VOICE_DOCS: Docs = {
	example: `run=$(curl -s https://bench.moq.dev/voice-latest.json | jq -r '.runs[0].run')
curl -s "https://bench.moq.dev/$run" | jq '.cells
  | map_values(.summary // {} | {late: ."uplink.end_of_turn_ms".median,
      arrived: ."uplink.speech_arrived_ms".median,
      trailing_lost_ms: ."uplink.trailing_lost_ms".median,
      wrong: ."uplink.wer".median, heard: ."uplink.speech_coverage_pct".median})'`,
	evidence: {
		"report.json": "The grader's metrics for this seed",
		"transcript.json": "What the caller said and what the agent's speech recognizer heard",
		"voice-timeline.jsonl":
			"One line per 10 ms of the caller's sentence: how late an agent that listens at normal speed heard it, or that it never arrived",
		"conversation.wav":
			"The caller on the left channel and what the agent received on the right, on one clock. Late speech plays late",
		"reply-timeline.jsonl":
			"The same as voice-timeline.jsonl for the agent's reply. In `aec` it says what arrived, but not when",
		"reply.wav": "The reply as synthesized on the left channel and what the caller heard on the right, on one clock",
		"adapter.json": "Transport, codec, route, repair features and versions, as observed while running",
		"backend.json": "Raw kernel counters for the link, and when each step was applied",
		"impairment.report.json": "The verdict that the speech crossed the impaired link",
		"presentation.json": "Where the reply was captured and the active call window in monotonic milliseconds",
		"wire_bytes_series.jsonl": "Bytes on the link over time",
		"profile.toml": "The network profile and its seed",
		"host.jsonl": "Host CPU and memory while it ran",
	},
	endpoints: [
		{
			path: "/voice-latest.json",
			about:
				"Every published Voice run, newest first. Each entry's `run` is the path to its run.json. Changes only when a whole run passes.",
		},
		{
			path: "/runs/voice-epoch-<epoch>/<run_id>/run.json",
			about:
				"One run: every metric of every cell, plus labels, units, networks, transcripts and versions. Never changes.",
		},
		{ path: "/runs/voice-epoch-<epoch>/<run_id>/files.json", about: "SHA-256 and size of every file in the run." },
		{
			path: "/runs/voice-epoch-<epoch>/<run_id>/<cell>/<seed>/<file>",
			about: "Raw evidence for one seed of one cell.",
		},
	],
	fields: {
		'cells["<adapter>/<scenario>/sender"]': "One stack on one test.",
		"cells[…].status": "`ok`, or `missing`, `void` or `failed` with a `reason`. A published run has only `ok`.",
		'cells[…].summary["<metric>"]': "`{median, iqr, min, max}` over the seeds, or null when any seed measured nothing.",
		'cells[…].seeds["<seed>"]':
			"`metrics`, the transcript in `heard`, its `errors`, and the observed route, codec, max latency (`budget_ms`), repair features and canceller. A null `decoder` means the reply decoder never ran.",
		"cells[…].seeds[…].rebinds":
			"From Epoch 4 on nat-rebind, 1 means the agent saw the caller at its new address and 0 means it never did. Both `rebind_ms` (address change) and `rebind_detected_ms` (stack detection) count from the start of the turn. A null detection time means the stack never reported the change.",
		"cells[…].seeds[…].errors":
			"`{word, heard}` for word number `word` of `caller.words`, where `heard` is null if it is gone, or `{before, heard}` for a word nobody said.",
		caller: "The sentence every caller says, split into `words`. `key` lists the ones that carry its facts.",
		'metrics["<metric>"]':
			"`label`, `unit`, `better` (`lower`, `higher` or `none` for a neutral cost) and `with` (metrics to report beside it). A `ratio` of 0.1 is 10%.",
		'adapters["<adapter>"].budgeted':
			"Whether the stack has a max latency to set. One without runs each test once, at the scenario without a `-max-<ms>` suffix.",
		'scenarios["<scenario>"]':
			"The link in each direction with every step, the max latency (`budget_ms`), and the `metrics` it scores. `<test>-max-<ms>` repeats a test at another max latency.",
		groups: "Tests that answer the same question.",
		notes: "What is not equal between stacks. Read these before comparing them.",
		"epoch, schema_version": "Compare runs only when both match.",
		contention_reruns:
			"Run-wide records of captures voided by host contention before rerun. `attempt` counts voids across the whole run, not per cell.",
	},
	rules: [
		"Never quote word error rate without `uplink.end_of_turn_ms`, or the other way round. Report `uplink.trailing_lost_ms` alongside both. A null delay means no speech arrived or the ending lost at least 200 ms of speech.",
		"Quote `uplink.speech_arrived_ms` with `uplink.end_of_turn_ms`. The first is when the last speech reached the agent, and the second adds the wait of an agent that listens no faster than people talk. Runs before epoch 3 have only the second.",
		"Quote `downlink.added_delay_ms` with `downlink.speech_coverage_pct`, `downlink.audio_coverage_pct` and `downlink.underruns`. It is how much further behind the reply fell after its first speech was heard: 0 if it never did, null if no speech arrived. A stack that skips late speech adds little and loses more. On a dropout at the start of a reply, read it beside `downlink.ttfa_ms`. Runs before epoch 4 do not have it, and `aec` never does.",
		"Never quote ViSQOL, word error rate or a delay without the metrics in its `with` list. They cover only what arrived.",
		"Never compare runs whose `epoch` or `schema_version` differ.",
		"Report the spread across seeds, not just the median.",
		"A null value has the meaning listed for that field. Never count it as zero.",
		"Direct stacks have no relay or SFU, so `resources.server.*` is null.",
		"Compare `resources.*` across runs only when `host` matches.",
		"Read `notes` first. Some rows are not set up the same way.",
	],
};
