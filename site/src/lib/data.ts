// The only place that reads benchmark JSON. Everything else gets the types below, and a run
// from a schema this file does not know stops the build.

import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { VoiceRun } from "@/lib/voice/run";

export type Suite = "av" | "voice";
/** Schema versions this site can read, by suite and epoch. Add one only after checking what changed. */
export const KNOWN: Record<Suite, Record<number, readonly number[]>> = {
	av: { 1: [10, 11, 12, 13, 14] },
	voice: { 1: [15, 16, 17, 18, 19] },
};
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

/** Metrics introduced by schema 12, shown as unavailable for retained runs. */
const V12_AV_UNAVAILABLE: Record<string, Metric> = {
	"video.latency_ms.p99": {
		label: "Video delay, 99th percentile",
		unit: "ms",
		better: "lower",
		about: "Unavailable in the retained A/V schema",
		short: "p99",
		unavailable: true,
		with: ["video.frames_received_pct", "video.freeze_pct"],
	},
	"audio.latency_ms.p99": {
		label: "Audio delay, 99th percentile",
		unit: "ms",
		better: "lower",
		about: "Unavailable in the retained A/V schema",
		short: "p99",
		unavailable: true,
		with: ["audio.audio_coverage_pct", "audio.silence_pct"],
	},
	"av_sync.lip_sync_ms.p99": {
		label: "Lip sync offset, 99th percentile",
		unit: "ms",
		better: "zero",
		about: "Unavailable in the retained A/V schema",
		short: "p99",
		unavailable: true,
		with: ["video.frames_received_pct", "video.freeze_pct", "audio.audio_coverage_pct", "audio.silence_pct"],
	},
	"video.recovery.time_to_720p_ms": {
		label: "Time back to 720p",
		unit: "ms",
		better: "lower",
		about: "Unavailable in the retained A/V schema",
		unavailable: true,
		with: ["video.frames_received_pct", "video.freeze_pct"],
	},
	"video.recovery.time_to_latency_ms": {
		label: "Time back to baseline delay",
		unit: "ms",
		better: "lower",
		about: "Unavailable in the retained A/V schema",
		unavailable: true,
		with: ["video.frames_received_pct", "video.freeze_pct", "video.latency_ms.p95"],
	},
};
const V13_AV_UNAVAILABLE: Record<string, Metric> = {
	"link.offered_bitrate_bps": {
		label: "Bitrate offered",
		unit: "bps",
		better: "none",
		about: "Unavailable in A/V schema 10–12",
		short: "offered",
		unavailable: true,
	},
};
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
	...V12_AV_UNAVAILABLE,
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
							{
								...found,
								metrics: {
									...found.metrics,
									[trailing]: null,
								},
							},
						]),
					),
				},
			];
		}),
	);
	return { ...value, metrics, scenarios, cells };
}

/** Add the schema-17 p99 metric to retained Voice schemas. */
function voiceLegacy(value: any): any {
	if (value?.suite !== "voice" || value.epoch !== 1 || ![15, 16].includes(value.schema_version)) return value;
	const key = "downlink.latency_ms.p99";
	const metric: Metric = {
		label: "Reply behind, 99th percentile",
		unit: "ms",
		better: "lower",
		about: `Unavailable in Voice schema ${value.schema_version}`,
		short: "p99",
		unavailable: true,
		with: ["downlink.audio_coverage_pct"],
	};
	const metrics = { ...value.metrics, [key]: metric };
	const scenarios = Object.fromEntries(
		Object.entries(value.scenarios).map(([name, scenario]: [string, any]) => [
			name,
			{
				...scenario,
				metrics:
					scenario.metrics.includes("downlink.latency_ms.p95") && !scenario.metrics.includes(key)
						? [...scenario.metrics, key]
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
					summary: { ...cell.summary, [key]: null },
					seeds: Object.fromEntries(
						Object.entries(cell.seeds).map(([seed, found]: [string, any]) => [
							seed,
							{
								...found,
								metrics: { ...found.metrics, [key]: null },
							},
						]),
					),
				},
			];
		}),
	);
	return { ...value, metrics, scenarios, cells };
}

/** Mark newer measurements unavailable without replacing any retained measurements. */
function avLegacy(value: any): any {
	if (value?.suite !== "av" || value.epoch !== 1 || ![10, 11, 12].includes(value.schema_version)) return value;
	const unavailable = {
		...(value.schema_version === 10 ? V10_AV_UNAVAILABLE : value.schema_version === 11 ? V12_AV_UNAVAILABLE : {}),
		...V13_AV_UNAVAILABLE,
	};
	const metrics = { ...value.metrics, ...unavailable };
	for (const key of ["video.vmaf.mean", "video.vmaf.p05"]) {
		const metric = metrics[key];
		if (metric) metrics[key] = { ...metric, with: [...new Set([...(metric.with ?? []), "link.offered_bitrate_bps"])] };
	}
	const scenarios = Object.fromEntries(
		Object.entries(value.scenarios).map(([name, scenario]: [string, any]) => {
			if (Array.isArray(scenario.metrics)) return [name, scenario];
			const dynamic = Object.values(scenario.links ?? {}).some((mode: any) =>
				Object.values(mode ?? {}).some((link: any) => (link?.steps?.length ?? 0) > 0),
			);
			const scored = Object.keys(metrics).filter((key) => dynamic || !key.startsWith("video.recovery."));
			return [name, { ...scenario, metrics: scored }];
		}),
	);
	const cells = Object.fromEntries(
		Object.entries(value.cells).map(([name, cell]: [string, any]) => {
			if (cell.status !== "ok") return [name, cell];
			return [
				name,
				{
					...cell,
					summary: {
						...cell.summary,
						...Object.fromEntries(Object.keys(unavailable).map((key) => [key, null])),
					},
					seeds: Object.fromEntries(
						Object.entries(cell.seeds).map(([seed, found]: [string, any]) => [
							seed,
							{
								...found,
								metrics: {
									...found.metrics,
									...Object.fromEntries(Object.keys(unavailable).map((key) => [key, null])),
								},
							},
						]),
					),
				},
			];
		}),
	);
	return { ...value, metrics, scenarios, cells };
}

export type Mode = "sender" | "receiver";
export type ResourceRole = Mode | "caller" | "agent" | "server";
/** `published` passed every check. `preview` is a partial local run. `synthetic` is made up. */
export type Kind = "published" | "preview" | "synthetic";
/** Three seeds in one row, or null when any seed could not be measured. */
export type Spread = { median: number; iqr: number; min: number; max: number };

export interface ContentionRerun {
	cell: string;
	seed: number;
	attempt: number;
	reason: string;
	timestamp_utc: string;
}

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
	metrics: string[];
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
	capabilities?: {
		min_latency: boolean;
		max_latency: boolean;
		decoupled_latency?: boolean;
	};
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
		| {
				name: string;
				width: number | null;
				height: number | null;
				frames_sent: number;
				bytes_sent: number;
		  }[]
		| null;
	latency_budget?: LatencyBudget | null;
	cpu_limited_pct?: number | null;
}

export type Measured<S> = {
	status: "ok";
	seeds: Record<string, S>;
	summary: Record<string, Spread | null>;
};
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
	contention_reruns?: ContentionRerun[];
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
	const run = avLegacy(voiceLegacy(voiceSchema15(value))) as Runs[Suite] & {
		format: number;
	};
	if (run.format !== FORMAT || run.suite !== suite)
		throw new Error(`${path}: unknown format ${run.format} for ${run.suite}`);
	if (!KNOWN[suite][run.epoch]?.includes(run.schema_version)) {
		throw new Error(`${path}: unknown epoch ${run.epoch}, schema version ${run.schema_version}`);
	}
	const current = suite === "av" ? 14 : 19;
	if (run.schema_version >= current && !Array.isArray(run.contention_reruns)) {
		throw new Error(`${path}: missing contention_reruns`);
	}
	if (run.contention_reruns !== undefined) {
		if (run.contention_reruns.length > 2) throw new Error(`${path}: too many contention_reruns`);
		for (const record of run.contention_reruns) {
			if (
				!record ||
				typeof record !== "object" ||
				Object.keys(record).sort().join(",") !== "attempt,cell,reason,seed,timestamp_utc" ||
				typeof record.cell !== "string" ||
				!record.cell ||
				!Number.isInteger(record.seed) ||
				record.seed < 0 ||
				!Number.isInteger(record.attempt) ||
				!(record.attempt >= 1 && record.attempt <= 2) ||
				typeof record.reason !== "string" ||
				!record.reason ||
				typeof record.timestamp_utc !== "string" ||
				!record.timestamp_utc.endsWith("Z") ||
				!Number.isFinite(Date.parse(record.timestamp_utc))
			) {
				throw new Error(`${path}: malformed contention_reruns record`);
			}
		}
	}
	if (!["published", "preview", "synthetic"].includes(run.kind)) throw new Error(`${path}: unknown kind ${run.kind}`);
	if (run.suite === "av" && run.schema_version >= 13) {
		for (const key of ["video.vmaf.mean", "video.vmaf.p05"]) {
			for (const rate of ["link.bitrate_bps", "link.offered_bitrate_bps"]) {
				if (!run.metrics[key]?.with?.includes(rate)) throw new Error(`${path}: ${key} needs ${rate}`);
			}
		}
	}
	if ("groups" in run && run.schema_version >= 18) {
		for (const [name, scenario] of Object.entries(run.scenarios)) {
			if (!scenario.blackout_ms) continue;
			for (const way of ["up", "down"] as const) {
				const link = scenario.links[way];
				const [loss, restored] = link.steps;
				if (link.steps.length !== 2 || loss.loss_pct !== 100 || restored.loss_pct !== 0)
					throw new Error(`${path}: ${name} needs a blackout and restoration in both directions`);
			}
		}
	}
	for (const [key, metric] of Object.entries(run.metrics)) {
		for (const other of metric.with ?? []) {
			if (!run.metrics[other]) throw new Error(`${path}: ${key} needs the missing metric ${other}`);
		}
	}
	// Each scenario names the metrics it actually scores. Retained bundles predate that list.
	const scored = (name: string) => {
		if ("groups" in run) return run.scenarios[name.split("/")[1]].metrics;
		const scenario = run.scenarios[name.split("/").slice(1, -1).join("/")];
		return scenario?.metrics.filter((key) => run.metrics[key]) ?? Object.keys(run.metrics);
	};
	for (const [name, cell] of Object.entries(run.cells)) {
		if (cell.status === "ok") {
			const keys = scored(name);
			for (const key of keys.flatMap((key) => [key, ...(run.metrics[key]?.with ?? [])])) {
				if (
					cell.summary[key] === undefined ||
					Object.values(cell.seeds as Record<string, { metrics: Seed["metrics"] }>).some(
						(seed) => seed.metrics[key] === undefined,
					)
				)
					throw new Error(`${path}: ${name} has no ${key}`);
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
export function roots(): {
	params: { root?: string };
	props: { suite: Suite };
}[] {
	const found = (["av", "voice"] as const).filter((suite) => runs(suite).length);
	return found.map((suite) => ({
		params: { root: suite === "av" ? undefined : suite },
		props: { suite },
	}));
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
	return {
		path,
		adapter,
		suite,
		scenario,
		mode: mode as Mode,
		href: `/${suite}/${scenario}/${mode}/${adapter}/`,
	};
}
