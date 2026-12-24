// What the published data is. The data page and llms.txt both say it from here.

/** Files every measured seed has. */
export const EVIDENCE = {
	"report.json": "The grader's metrics for this seed",
	"timeline.jsonl": "One line per captured frame: delay, lip sync, freeze, size, warmup or scored",
	"comparison.mp4": "Source and received video side by side",
	"adapter.json": "Transport, codecs, route, layers and versions, as observed while running",
	"impairment.report.json": "Kernel counters that prove the media crossed the impaired link",
	"presentation.json": "How frames were captured on screen",
	"profile.toml": "The network profile and its seed",
	"host.jsonl": "Host CPU and memory while it ran",
} as const;

export const ENDPOINTS = [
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
	{
		path: "/trends/<suite>/<scenario>.json",
		about: "One network's history as [median, lowest, highest], by direction and stack.",
	},
];

export const FIELDS = {
	'cells["<adapter>/<suite>/<scenario>/<mode>"]':
		"`mode` is `sender` when the impaired client sends, `receiver` when it receives.",
	"cells[…].status": "`ok`, or `missing`, `void` or `failed` with a `reason`. A published run has only `ok`.",
	'cells[…].summary["<metric>"]': "`{median, iqr, min, max}` over the seeds, or null when any seed measured nothing.",
	'cells[…].seeds["<seed>"]': "`metrics`, plus the observed encoder, decoder, route, byte counts and layers.",
	'metrics["<metric>"]':
		"`label`, `unit`, `better` (`lower`, `higher` or `zero`) and `with`: metrics you must report beside it.",
	'scenarios["<suite>/<scenario>"]': "The exact link in each direction, with every capacity step.",
	"epoch, schema_version": "Compare runs only when both match.",
};

export const RULES = [
	"Never quote VMAF or ViSQOL without the metrics in its `with` list. They score only what arrived.",
	"Never compare runs whose `epoch` or `schema_version` differ.",
	"Report the spread across seeds, not just the median.",
	"Null means nothing was measured. It is not zero.",
];
