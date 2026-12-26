// The only place that reads benchmark JSON. Everything else gets the types below, and a run
// from a schema this file does not know stops the build.

import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { VoiceRun } from "@/lib/voice/run";

export type Suite = "av" | "voice";
/** Schema versions this site can read, by suite and epoch. Add one only after checking what changed. */
export const KNOWN: Record<Suite, Record<number, readonly number[]>> = { av: { 1: [10, 11] }, voice: { 1: [15, 16] } };
const LATEST = { av: "latest.json", voice: "voice-latest.json" };
const FORMAT = 1;

const V15_TRAILING: Metric = {
	label: "Speech lost at the end",
	unit: "ms",
	better: "lower",
	about: "Unavailable in Voice schema 15",
	short: "lost at end",
	unavailable: true,
	with: ["uplink.end_of_turn_ms"],
};

/** Metrics introduced by schema 11, shown as unavailable for retained schema-10 runs. */
const V10_AV_UNAVAILABLE: Record<string, Metric> = {
	"video.cadence_jitter_ms": {
		label: "Cadence jitter, 95th percentile",
		unit: "ms",
		better: "lower",
		about: "Unavailable in A/V schema 10",
		short: "jitter",
		unavailable: true,
	},
	"video.unreadable_frames": {
		label: "Unreadable frame IDs",
		unit: "",
		better: "lower",
		about: "Unavailable in A/V schema 10",
		short: "unreadable",
		unavailable: true,
	},
	"av_sync.lip_sync_ms.p05": {
		label: "Lip sync offset, 5th percentile",
		unit: "ms",
		better: "zero",
		about: "Unavailable in A/V schema 10",
		short: "p05",
		unavailable: true,
	},
	"av_sync.lip_sync_ms.abs_p95": {
		label: "Absolute lip sync offset, 95th percentile",
		unit: "ms",
		better: "lower",
		about: "Unavailable in A/V schema 10",
		short: "absolute p95",
		unavailable: true,
	},
};

/** Add the schema-16 ending metric as an explicit unavailable value to retained schema-15 runs. */
function voiceSchema15(value: any): any {
	if (value?.suite !== "voice" || value.epoch !== 1 || value.schema_version !== 15) return value;
	const trailing = "uplink.trailing_lost_ms";
	const metrics = { ...value.metrics, [trailing]: V15_TRAILING };
	const scenarios = Object.fromEntries(
		Object.entries(value.scenarios).map(([name, scenario]: [string, any]) => [
			name,
			{
				...scenario,
				metrics:
					scenario.metrics.includes("uplink.end_of_turn_ms") && !scenario.metrics.includes(trailing)
						? [...scenario.metrics, trailing]
						: scenario.metrics,
			},
		]),
	);
	const cells = Object.fromEntries(
		Object.entries(value.cells).map(([name, cell]: [string, any]) => {
			if (cell.status !== "ok") return [name, cell];
			return [
				name,
				{
					...cell,
					summary: { ...cell.summary, [trailing]: null },
					seeds: Object.fromEntries(
						Object.entries(cell.seeds).map(([seed, found]: [string, any]) => [
							seed,
							{ ...found, metrics: { ...found.metrics, [trailing]: null } },
						]),
					),
				},
			];
		}),
	);
	return { ...value, metrics, scenarios, cells };
}

/** Add schema-11 metrics as explicit unavailable values to retained schema-10 A/V runs. */
function avSchema10(value: any): any {
	if (value?.suite !== "av" || value.epoch !== 1 || value.schema_version !== 10) return value;
	const metrics = { ...value.metrics, ...V10_AV_UNAVAILABLE };
	const cells = Object.fromEntries(
		Object.entries(value.cells).map(([name, cell]: [string, any]) => {
			if (cell.status !== "ok") return [name, cell];
			return [
				name,
				{
					...cell,
					summary: {
						...cell.summary,
						...Object.fromEntries(Object.keys(V10_AV_UNAVAILABLE).map((key) => [key, null])),
					},
					seeds: Object.fromEntries(
						Object.entries(cell.seeds).map(([seed, found]: [string, any]) => [
							seed,
							{
								...found,
								metrics: {
									...found.metrics,
									...Object.fromEntries(Object.keys(V10_AV_UNAVAILABLE).map((key) => [key, null])),
								},
							},
						]),
					),
				},
			];
		}),
	);
	return { ...value, metrics, cells };
}

export type Mode = "sender" | "receiver";
export type ResourceRole = Mode | "caller" | "agent" | "server";
/** `published` passed every check. `preview` is a partial local run. `synthetic` is made up. */
export type Kind = "published" | "preview" | "synthetic";
/** Three seeds in one row, or null when any seed could not be measured. */
export type Spread = { median: number; iqr: number; min: number; max: number };

export interface Metric {
	label: string;
	unit: string;
	/** `none` is a cost to weigh, not a score. */
	better: "lower" | "higher" | "zero" | "none";
	/** True strictly for objective delivery completeness metrics that receive heat shading. */
	objective?: boolean;
	about: string;
	/** Fixed ends for a score that has them. */
	scale?: [number, number];
	/** What to call it in a few letters beside another metric. */
	short?: string;
	/** The metric was not recorded by a retained legacy schema. */
	unavailable?: boolean;
	/** Metrics that must be shown wherever this one is. */
	with?: string[];
}

export interface Link {
	delay_ms: number;
	jitter_ms: number;
	loss_pct: number;
	bits_per_second: number | null;
	queue_ms: number | null;
	batch: { count: number; window: string } | null;
	steps: { at_s: number; bits_per_second: number }[];
}

export interface Scenario {
	label: string;
	about: string;
	duration_s: number;
	preset?: string | null;
	min_latency_ms?: number | null;
	max_latency_ms?: number | null;
	links: Record<Mode, { up: Link; down: Link }>;
}

export interface Adapter {
	label: string;
	stack: string;
	transport: string;
	topology: string;
	capabilities?: { min_latency: boolean; max_latency: boolean; decoupled_latency?: boolean };
	versions: Record<string, string> | null;
}

export interface LatencyBudget {
	requested_min_ms: number | null;
	requested_max_ms: number | null;
	applied_min_ms: number | null;
	applied_max_ms: number | null;
}

export interface Note {
	about: string;
	suites?: string[];
	groups?: string[];
	metrics?: string[];
	adapters?: string[];
	url?: string;
}

export interface Seed {
	metrics: Record<string, number | null>;
	resolutions: Record<string, number>;
	encoder: string;
	decoder: string;
	h264_profile: string;
	audio_bitrate_bps: number;
	opus_mode: "voip" | "audio" | null;
	hop: { local?: string; remote: string };
	presentation: "runner" | "browser";
	encoded_bytes: number;
	impaired_bytes: number;
	layers:
		| { name: string; width: number | null; height: number | null; frames_sent: number; bytes_sent: number }[]
		| null;
	latency_budget?: LatencyBudget | null;
	cpu_limited_pct?: number | null;
}

export type Measured<S> = { status: "ok"; seeds: Record<string, S>; summary: Record<string, Spread | null> };
export type Cell<S = Seed> = Measured<S> | { status: "missing" | "void" | "failed"; reason: string };

/** What every run has, whatever it measured. */
export interface AnyRun<S extends { metrics: Seed["metrics"] } = Pick<Seed, "metrics">> {
	suite: Suite;
	kind: Kind;
	run_id: string;
	started_at: string;
	commit: string;
	epoch: number;
	schema_version: number;
	seeds: number[];
	host: { cpu: string; arch: string; cores: number; kernel: string };
	metrics: Record<string, Metric>;
	adapters: Record<string, Adapter>;
	cells: Record<string, Cell<S>>;
	/** Where the evidence lives, with a trailing slash. */
	base: string;
}

/** A run of live video calls. */
export interface Run extends AnyRun<Seed> {
	warmup_s: number;
	suites: Record<string, { label: string; about: string; scenarios: string[] }>;
	scenarios: Record<string, Scenario>;
	notes?: Note[];
}

interface Runs {
	av: Run;
	voice: VoiceRun;
}

/** Accept a run only if this site knows how to read every field of its schema. */
export function parse<S extends Suite>(value: unknown, path: string, suite: S): Runs[S] {
	const run = avSchema10(voiceSchema15(value)) as Runs[Suite] & { format: number };
	if (run.format !== FORMAT || run.suite !== suite)
		throw new Error(`${path}: unknown format ${run.format} for ${run.suite}`);
	if (!KNOWN[suite][run.epoch]?.includes(run.schema_version)) {
		throw new Error(`${path}: unknown epoch ${run.epoch}, schema version ${run.schema_version}`);
	}
	if (!["published", "preview", "synthetic"].includes(run.kind)) throw new Error(`${path}: unknown kind ${run.kind}`);
	for (const [key, metric] of Object.entries(run.metrics)) {
		for (const other of metric.with ?? []) {
			if (!run.metrics[other]) throw new Error(`${path}: ${key} needs the missing metric ${other}`);
		}
	}
	// A Voice scenario is scored only on what it tests, and a video call on everything.
	const scored = (name: string) =>
		"groups" in run ? run.scenarios[name.split("/")[1]].metrics : Object.keys(run.metrics);
	for (const [name, cell] of Object.entries(run.cells)) {
		if (cell.status === "ok") {
			for (const key of scored(name).flatMap((key) => [key, ...(run.metrics[key].with ?? [])])) {
				if (cell.summary[key] === undefined) throw new Error(`${path}: ${name} has no ${key}`);
			}
		} else if (!["missing", "void", "failed"].includes(cell.status) || !cell.reason) {
			throw new Error(`${path}: ${name} has the unknown state ${cell.status}`);
		} else if (run.kind === "published") {
			throw new Error(`${path}: ${name} is ${cell.status} in a published run`);
		}
	}
	return { ...run, base: path.replace(/[^/]*$/, "") } as unknown as Runs[S];
}

/** Read every run of a suite in a folder laid out like the bucket, newest first. */
export function load<S extends Suite>(root: string, suite: S): Runs[S][] {
	const read = (path: string) => JSON.parse(readFileSync(join(root, path), "utf8"));
	const latest = read(LATEST[suite]);
	if (latest.format !== FORMAT || latest.suite !== suite)
		throw new Error(`${LATEST[suite]}: unknown format ${latest.format} for ${latest.suite}`);
	return (latest.runs as { run: string }[]).map((entry) => parse(read(entry.run), `/${entry.run}`, suite));
}

const cached: { [S in Suite]?: Runs[S][] } = {};

/** The runs of a suite that this build shows, or none before its first. A public build accepts only published ones. */
export function runs<S extends Suite = "av">(suite = "av" as S): Runs[S][] {
	const held = cached[suite];
	if (held) return held;
	const root = process.env.BENCH_DATA;
	if (!root) throw new Error("set BENCH_DATA to a folder from `python3 -m publish pull`, `preview` or `synthetic`");
	const found = load(root, suite);
	const kinds = [...new Set(found.map((run) => run.kind))];
	if (process.env.BENCH_PUBLIC === "1" && kinds.some((kind) => kind !== "published")) {
		throw new Error(`a public build cannot show ${kinds.join(" and ")} data`);
	}
	if (kinds.length > 1) throw new Error(`cannot mix ${kinds.join(" and ")} runs`);
	(cached as Record<Suite, unknown>)[suite] = found;
	return found;
}

/** Where each suite with a run has its own copy of a page: videos at the root, and Voice under /voice/. */
export function roots(): { params: { root?: string }; props: { suite: Suite } }[] {
	const found = (["av", "voice"] as const).filter((suite) => runs(suite).length);
	return found.map((suite) => ({ params: { root: suite === "av" ? undefined : suite }, props: { suite } }));
}

/** The newest run of a suite. Only a page's `getStaticPaths` can come before the first, and gets nothing. */
export function latest<S extends Suite = "av">(suite = "av" as S): Runs[S] {
	return runs(suite)[0];
}

export interface CellRef {
	/** The key in `run.cells`, which is also the evidence folder. */
	path: string;
	adapter: string;
	suite: string;
	scenario: string;
	mode: Mode;
	/** The cell's own page. */
	href: string;
}

/** Split a cell's key into its parts. */
export function ref(path: string): CellRef {
	const [adapter, suite, scenario, mode] = path.split("/");
	return { path, adapter, suite, scenario, mode: mode as Mode, href: `/${suite}/${scenario}/${mode}/${adapter}/` };
}
