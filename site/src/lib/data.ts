// The only place that reads benchmark JSON. Everything else gets the types below, and a run
// from a schema this file does not know stops the build.

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { EPOCHS as AV_EPOCHS, tables as avTables, readableEpoch as readableAvEpoch } from "@/lib/av/registry";
import { clip } from "@/lib/clip";
import { EPOCHS, readableEpoch, tables } from "@/lib/voice/registry";
import type { VoiceRun } from "@/lib/voice/run";

export type Suite = "av" | "voice";
/** The schema version of each epoch this site can read, by suite. Voice lists its own in `profiles/voice/epochs.toml`. */
export const KNOWN: Record<Suite, Record<number, number>> = { av: AV_EPOCHS, voice: EPOCHS };
const LATEST = { av: "latest.json", voice: "voice-latest.json" };
const FORMAT = 1;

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

/** Metrics that a page shows together. */
export interface Table {
	label: string;
	keys: string[];
}
export interface Column {
	key: string;
	label: string;
	scale?: number;
	chart?: string | string[];
}

export interface Link {
	delay_ms: number;
	jitter_ms: number;
	loss_pct: number;
	bits_per_second: number | null;
	queue_ms: number | null;
	batch: { count: number; window: string } | null;
	steps: { at_s: number; bits_per_second: number }[];
	cross_traffic: {
		protocol: "tcp";
		cc: "cubic";
		start_s: number;
		stop_s: number;
		flows: number;
		min_peak_backlog_ratio: number;
	} | null;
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
	tables?: Table[];
	columns?: Column[];
	adapters: Record<string, Adapter>;
	cells: Record<string, Cell<S>>;
	/** Where the evidence lives, with a trailing slash. */
	base: string;
}

/** A run of live video calls. */
export interface Run extends AnyRun<Seed> {
	warmup_s: number;
	/** The picture every cell plays, a key of `CLIPS`. Epoch 1 predates the choice. */
	clip?: string;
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
	const run = value as Runs[Suite] & {
		format: number;
	};
	if (run.format !== FORMAT || run.suite !== suite)
		throw new Error(`${path}: unknown format ${run.format} for ${run.suite}`);
	if (KNOWN[suite][run.epoch] !== run.schema_version) {
		throw new Error(`${path}: unknown epoch ${run.epoch}, schema version ${run.schema_version}`);
	}
	if (!Array.isArray(run.contention_reruns)) throw new Error(`${path}: missing contention_reruns`);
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
	if (!["published", "preview", "synthetic"].includes(run.kind)) throw new Error(`${path}: unknown kind ${run.kind}`);
	if (suite === "av" && !readableAvEpoch(run.epoch, run.kind)) {
		throw new Error(
			`${path}: A/V epoch ${run.epoch} is staged, so select it with BENCH_AV_EPOCH and never as a published run`,
		);
	}
	if (suite === "voice" && !readableEpoch(run.epoch, run.kind)) {
		throw new Error(
			`${path}: Voice epoch ${run.epoch} is staged, so select it with BENCH_VOICE_EPOCH and never as a published run`,
		);
	}
	if (run.suite === "av") {
		const av = run as Run;
		if (av.schema_version >= 16 && !av.clip) throw new Error(`${path}: missing clip`);
		if (av.clip !== undefined) clip(av);
		for (const key of ["video.vmaf.mean", "video.vmaf.p05"]) {
			for (const rate of ["link.bitrate_bps", "link.offered_bitrate_bps"]) {
				if (!run.metrics[key]?.with?.includes(rate)) throw new Error(`${path}: ${key} needs ${rate}`);
			}
		}
	}
	if ("groups" in run || "suites" in run) {
		// Epoch 1 A/V bundles never carried tables. Rebuild them even when a
		// caller previously parsed the same object and attached derived tables,
		// so retained bundles can omit metrics added by later schemas.
		if (suite === "av" && run.epoch === 1) run.tables = avTables(run);
		else run.tables ??= suite === "av" ? avTables(run) : tables(run);
		const placed = run.tables.flatMap((table) => table.keys).sort();
		if (placed.join() !== Object.keys(run.metrics).sort().join())
			throw new Error(`${path}: the tables do not hold every metric once`);
		for (const [name, scenario] of Object.entries(run.scenarios)) {
			if (!scenario.blackout_ms) continue;
			const { links, seed_links: seeds } = scenario;
			if (seeds && run.seeds.some((seed) => !seeds[seed])) throw new Error(`${path}: ${name} needs every seed's links`);
			for (const { up, down } of [links, ...Object.values(seeds ?? {})]) {
				for (const { steps } of [up, down]) {
					const [loss, restored] = steps;
					if (steps.length !== 2 || loss.loss_pct !== 100 || restored.loss_pct !== 0)
						throw new Error(`${path}: ${name} needs a blackout and restoration in both directions`);
				}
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
