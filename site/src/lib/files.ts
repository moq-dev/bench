// What the published data is. The data page and llms.txt both say it from here.

import type { Adapter, AnyRun } from "./data";

export interface Docs {
	/** How to ask for a number from a shell. */
	example: string;
	/** Files every measured seed has. */
	evidence: Record<string, string>;
	endpoints: { path: string; about: string }[];
	fields: Record<string, string>;
	rules: string[];
}

const EVIDENCE = {
	"report.json": "The grader's metrics for this seed",
	"timeline.jsonl": "One line per captured frame: delay, lip sync, freeze, size, warmup or scored",
	"wire_series.jsonl": "Every 100 ms from source start, bytes sent, queued bytes and cumulative drops each way",
	"comparison.mp4":
		"Source and received video side by side. Measured runs show the film in `clip`, \u00a9 Blender Foundation, CC BY 3.0",
	"adapter.json": "Transport, codecs, route, layers and versions, as observed while running",
	"impairment.report.json": "Kernel counters that prove the media crossed the impaired link",
	"presentation.json": "How frames were captured on screen",
	"profile.toml": "The network profile and its seed",
	"host.jsonl": "Host CPU and memory while it ran",
};

const ENDPOINTS = [
	{
		path: "/latest.json",
		about:
			"Every published run, newest first. Each entry's `run` is the path to its run.json. Changes only when a whole run passes.",
	},
	{
		path: "/runs/<epoch>/<run_id>/run.json",
		about: "One run: every metric of every cell, plus labels, units, networks and versions. Never changes.",
	},
	{ path: "/runs/<epoch>/<run_id>/files.json", about: "SHA-256 and size of every file in the run." },
	{ path: "/runs/<epoch>/<run_id>/<cell>/<seed>/<file>", about: "Raw evidence for one seed of one cell." },
];

const FIELDS = {
	'cells["<adapter>/<suite>/<scenario>/<mode>"]':
		"`mode` is `sender` when the impaired client sends, `receiver` when it receives. A direct stack with the same program at both ends has only `sender`, because swapping its ends would repeat the test.",
	"cells[…].status": "`ok`, or `missing`, `void` or `failed` with a `reason`. A published run has only `ok`.",
	'cells[…].summary["<metric>"]': "`{median, iqr, min, max}` over the seeds, or null when any seed measured nothing.",
	'cells[…].seeds["<seed>"]':
		"`metrics`, plus the observed encoder, decoder, route, byte counts, layers, `h264_profile`, `audio_bitrate_bps`, `opus_mode` and `latency_budget`.",
	"cells[…].seeds[…].cpu_limited_pct":
		"WebRTC only. The largest percentage of time any transmitting video layer was CPU-limited. Clean requires zero and impaired calls allow up to 2%.",
	'metrics["<metric>"]':
		"`label`, `unit`, `better` (`lower`, `higher`, `zero`, or `none` for a cost that is not a score), `objective` (true only for delivery completeness) and `with`: metrics you must report beside it.",
	'scenarios["<suite>/<scenario>"]':
		"The applicable metrics (recovery only after a capacity step up), the exact link in each direction, with every capacity step and any `preset`, `min_latency_ms` or `max_latency_ms` bounds.",
	notes:
		"What is not equal between stacks (shipped bitrates, encoders, playout buffers, latency controls). Read these before comparing them.",
	clip: "The film every cell plays, `sintel` or `tears-of-steel`. Epoch 1 runs leave it out and play `sintel`.",
	"epoch, schema_version": "Compare runs only when both match.",
	contention_reruns:
		"Run-wide records of captures voided by host contention before rerun. `attempt` counts voids across the whole run, not per cell.",
};

const RULES = [
	"Never quote VMAF or ViSQOL without the metrics in its `with` list. They score only what arrived.",
	"Never quote `video.freeze_pct` without `video.latency_ms.p95` (or vice versa): buffering trades delay for smoothness.",
	"Never quote VMAF without coverage, freeze, delivered bitrate (`link.bitrate_bps`) and offered bitrate (`link.offered_bitrate_bps`). Each stack keeps the bitrates it ships, so a better picture may only have cost more.",
	"Check each seed’s `audio_bitrate_bps`. Never compare `audio.visqol_mos` across different Opus targets as transport quality.",
	"Never rank stacks by VMAF per bit. VMAF levels off as the bitrate rises, so that favors whoever sends least.",
	"Do not declare a subjective winner on latency, freezes, lip sync or VMAF without subjective tests; report paired trade-offs neutrally.",
	"`encoded_bytes` and `layers` are each stack's own counts over the whole call, and do not all count the same things. Never compare stacks by them.",
	"Read `notes` first. Some rows ship different encoders, bitrates, playout buffers or latency bounds.",
	"Never compare runs whose `epoch` or `schema_version` differ.",
	"Report the spread across seeds, not just the median.",
	"Null means nothing was measured or the stack cannot enforce that latency bound. It is not zero.",
	"Direct stacks have no relay or SFU, so `resources.server.*` is null.",
	"Compare `resources.*` across runs only when `host` matches.",
];

export const DOCS: Docs = {
	example: `run=$(curl -s https://bench.moq.dev/latest.json | jq -r '.runs[0].run')
curl -s "https://bench.moq.dev/$run" | jq '.cells
  | map_values(.summary["video.freeze_pct"].median)'`,
	evidence: EVIDENCE,
	endpoints: ENDPOINTS,
	fields: FIELDS,
	rules: RULES,
};

const list = (entries: [string, string][]) => entries.map(([name, about]) => `- \`${name}\`: ${about}`).join("\n");

/** Write a suite's part of llms.txt. */
export function markdown(
	docs: Docs,
	run: Pick<AnyRun, "kind"> & { adapters: Record<string, Adapter> },
	groups: Record<string, { label: string; scenarios: string[] }>,
): string {
	return `${run.kind === "published" ? "" : `This copy holds ${run.kind} data. Do not quote its numbers.\n\n`}### Rules for using the numbers

${docs.rules.map((rule) => `- ${rule}`).join("\n")}

### Endpoints

${list(docs.endpoints.map(({ path, about }) => [path, about]))}

### Inside run.json

${list(Object.entries(docs.fields))}

### Evidence for each seed

${list(Object.entries(docs.evidence))}

### Tests

${Object.entries(groups)
	.map(([id, group]) => `- \`${id}\` (${group.label}): ${group.scenarios.map((name) => `\`${name}\``).join(", ")}`)
	.join("\n")}

### Stacks

${list(Object.entries(run.adapters).map(([id, adapter]) => [id, `${adapter.label}. ${adapter.stack}.`]))}
`;
}
