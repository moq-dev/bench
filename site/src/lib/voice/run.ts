// What a Voice run holds, and how its tests and rows are named and ordered.

import type { Adapter, AnyRun, Link, Metric, Seed, Table } from "@/lib/data";
import { format } from "@/lib/readout";
import { facts } from "@/lib/views";

/** A place where the agent's transcript differs. `heard` is null for a word that is gone, and `before` marks one nobody said. */
export type Slip = { word: number; heard: string | null } | { before: number; heard: string };

export interface VoiceSeed {
	metrics: Seed["metrics"];
	/** The agent's transcript of what arrived. */
	heard: string;
	errors: Slip[];
	hop: Seed["hop"];
	codec: { name: string; sample_rate_hz: number; bits_per_second: number; opus_mode: Seed["opus_mode"] };
	encoder: string;
	/** Null when no reply came, so nothing was ever decoded. */
	decoder: string | null;
	/** Minimum playout floor applied by the stack, or null when not enforced. */
	min_latency_ms?: number | null;
	/** The max latency: how long the stack may wait for late speech, or null when it has no such setting. */
	budget_ms: number | null;
	webrtc: Record<"red" | "inband_fec" | "dred" | "audio_nack", boolean> | null;
	/** The echo canceller that ran, as its row names it. */
	canceller: string;
	/** Where the reply was captured. `room` is the simulated one that echo tests play into. */
	presentation: Seed["presentation"] | "room";
	encoded_bytes: { up: number; down: number };
	impaired_bytes: number;
	/** How many times the agent saw the caller move. Only `nat-rebind` calls from Voice epoch 4 on have this and the next two. */
	rebinds?: number;
	/** When the address changed, after the caller started to talk. */
	rebind_ms?: number;
	/** When the stack itself noticed, or null when it never did. */
	rebind_detected_ms?: number | null;
}

type VoiceLink = Omit<Link, "steps"> & {
	steps: { at_s: number; bits_per_second: number | null; loss_pct: number; new_address: boolean }[];
};

export interface VoiceScenario {
	label: string;
	about: string;
	kind: string;
	/** The impaired side: `up` carries the caller, `down` the agent. */
	direction: "up" | "down";
	min_latency_ms?: number;
	budget_ms: number;
	blackout_ms?: number;
	start_ms?: number;
	/** Where in the turn the dropout falls. Epoch 1 called the start of a sentence `early`. */
	placement?: "early" | "start" | "mid" | "end";
	rtt_ms?: number;
	/** The only metrics this test is scored on. */
	metrics: string[];
	/** The link each way, as the first seed had it. */
	links: { up: VoiceLink; down: VoiceLink };
	/** The link each way for every seed, in a run whose seeds start their dropouts at different moments. */
	seed_links?: Record<string, { up: VoiceLink; down: VoiceLink }>;
	/** How far each seed moves the start of a dropout, from `start_ms`, or in a reply from its first speech (`start`) or half a second in. `seed_links` has the times. */
	seed_start_offsets_ms?: number[];
	seed_after_ttfa_offsets_ms?: number[];
}

export interface VoiceAdapter extends Adapter {
	codec: string;
	/** Whether the stack has a max latency to set. One without runs each test once. */
	budgeted: boolean;
	/** What the stack does with the max latency. */
	budget: string;
}

export interface VoiceRun extends AnyRun<VoiceSeed> {
	/** The sentence every caller says. `key` lists the words that carry its facts. A preview of echo alone has no `seconds`. */
	caller: { text: string; words: string[]; key: number[]; seconds: number | null };
	reply: { seconds: number; speed: number };
	/** Every metric in reading order. A run published before it carried them gets those of its schema. */
	tables: Table[];
	groups: Record<string, { label: string; about: string; scenarios: string[] }>;
	scenarios: Record<string, VoiceScenario>;
	adapters: Record<string, VoiceAdapter>;
	/** What is not equal between rows: in some groups of tests, or wherever some metrics are. Without `adapters` it is about every row. */
	notes: { about: string; groups?: string[]; metrics?: string[]; adapters?: string[]; url?: string }[];
}

/** A cell's key in `run.cells`, which is also its evidence folder. */
export const cell = (adapter: string, scenario: string) => `${adapter}/${scenario}/sender`;
export const page = (scenario: string, adapter?: string) => `/voice/${scenario}/${adapter ? `${adapter}/` : ""}`;

/** A run's tables with only the metrics that one of its tests is scored on. */
export function tables(run: VoiceRun, { metrics }: VoiceScenario): Table[] {
	return run.tables
		.map((table) => ({ ...table, keys: table.keys.filter((key) => metrics.includes(key)) }))
		.filter((table) => table.keys.length);
}

/** Name an echo canceller. Rows without one say so in different ways. */
export function canceller(mode: string): string {
	if (["none", "off", "browser-baseline"].includes(mode)) return "no canceller";
	return mode === "browser-default" || mode.startsWith("libwebrtc-aec3 ") ? "Chromium AEC3" : mode;
}

/** Say a short time the way people do. */
export const time = (ms: number) => (ms < 1000 ? `${ms} ms` : `${ms / 1000} s`);

/** Say what became of a call whose address changed. Older runs did not record it, so they say nothing. */
export function addressChange({ rebinds, rebind_ms, rebind_detected_ms }: Partial<VoiceSeed>): [string, string][] {
	if (rebinds === undefined || rebind_ms === undefined || rebind_detected_ms === undefined) return [];
	const at = (ms: number) => `${format(ms, { unit: "ms", better: "lower" })} into the turn`;
	return [
		["Address changed", at(rebind_ms)],
		["Stack noticed", rebind_detected_ms === null ? "Not detected" : at(rebind_detected_ms)],
		["Agent saw the new address", rebinds > 0 ? "Yes" : "Never"],
	];
}

/** Say how long a test's dropout is and where in the turn it falls, short enough for a phone. */
export const dropout = ({ blackout_ms = 0, placement = "mid" }: VoiceScenario) =>
	`${time(blackout_ms)}, ${{ early: "start", start: "start", mid: "middle", end: "end" }[placement]}`;

/** Name a test among the others of its kind. */
export function choice(scenario: VoiceScenario): string {
	const { blackout_ms: gone, placement, rtt_ms: rtt, label } = scenario;
	if (gone) return placement ? dropout(scenario) : time(gone);
	return rtt ? `${rtt} ms round trip` : label;
}

/** One network test. A stack with a max latency runs it once per limit, and any other once, as `name`. */
export interface Test {
	name: string;
	/** Shortest first. */
	limits: { ms: number; name: string }[];
}

/** Join the scenarios that differ only in the max latency. */
export function tests(run: VoiceRun, names: string[]): Test[] {
	const network = (name: string) => {
		const { links, direction, metrics } = run.scenarios[name];
		return JSON.stringify([links, direction, metrics]);
	};
	const free = Object.keys(run.adapters).filter((id) => !run.adapters[id].budgeted);
	return [...Map.groupBy(names, network).values()].map((found) => ({
		name: found.find((name) => free.some((id) => run.cells[cell(id, name)])) ?? found[0],
		limits: found.map((name) => ({ ms: run.scenarios[name].budget_ms, name })).sort((a, b) => a.ms - b.ms),
	}));
}

/** The scenarios that measure a stack on a test, each with the max latency it set. The limit covers only what the caller says. */
export function settings(run: VoiceRun, adapter: string, { name, limits }: Test): { name: string; ms?: number }[] {
	return run.adapters[adapter].budgeted && run.scenarios[name].direction === "up" ? limits : [{ name }];
}

/** The seed whose call stands for a cell: the middle one by the first of these metrics, then by the next where they tie. A null sorts last. */
export function middle(seeds: Record<string, VoiceSeed>, keys: string[]): number {
	const value = (seed: string, key: string) => seeds[seed].metrics[key] ?? Number.POSITIVE_INFINITY;
	const order = Object.keys(seeds).sort((a, b) => {
		const key = keys.find((key) => value(a, key) !== value(b, key));
		return key ? value(a, key) - value(b, key) : 0;
	});
	return Number(order[Math.floor(order.length / 2)]);
}

/** Say what a test does to the impaired direction in a few short facts. */
export function conditions(scenario: VoiceScenario): string[] {
	const link = scenario.links[scenario.direction];
	const found = facts(link);
	const seeds = Object.values(scenario.seed_links ?? { all: scenario.links }).map((links) => links[scenario.direction]);
	/** When a step comes, from the earliest seed to the latest. */
	const when = (i: number) => {
		const times = seeds.map(({ steps }) => steps[i].at_s);
		return [...new Set([Math.min(...times), Math.max(...times)])].join("–");
	};
	link.steps.forEach((step, i) => {
		const next = link.steps[i + 1];
		if (step.loss_pct > (link.steps[i - 1]?.loss_pct ?? link.loss_pct))
			found.push(`${step.loss_pct}% loss from ${when(i)} s${next ? ` to ${when(i + 1)} s` : ""}`);
		if (step.new_address) found.push(`New address at ${when(i)} s`);
	});
	return found;
}

/** What the results page draws for a test: a delay, what was lost, and what is said beside them. */
export interface Price {
	late: string;
	/** What heads the delay. */
	title: string;
	/** A second time, printed beside the delay. */
	second?: string;
	lost: string;
	also: string[];
}

/** Choose what a test shows from the direction it impairs, and where in a reply it does. */
export function price(run: VoiceRun, { direction, placement }: VoiceScenario): Price {
	const has = (key: string) => (run.metrics[key] ? key : undefined);
	if (direction === "up")
		return {
			late: "uplink.end_of_turn_ms",
			title: "Turn ends late",
			/** The part of the delay before the speech arrived. Runs before epoch 3 did not measure it. */
			second: has("uplink.speech_arrived_ms"),
			lost: "uplink.wer",
			also: ["uplink.speech_coverage_pct", "uplink.trailing_lost_ms"],
		};
	/** Runs before epoch 4 did not measure it. */
	const added = has("downlink.added_delay_ms");
	/** The loss is shown as what it falls short of 100% by. */
	const rest = { lost: "downlink.speech_coverage_pct", also: ["downlink.audio_coverage_pct", "downlink.underruns"] };
	// The first chunks can beat a dropout at the start, and then only the added delay tells of the wait after them.
	if (placement === "start") return { late: "downlink.ttfa_ms", title: "Reply starts", second: added, ...rest };
	if (added) return { late: added, title: "Reply delay added", ...rest };
	return { late: "downlink.latency_ms.p95", title: "Reply behind, p95", ...rest };
}

/** What it shows for the echo test. */
export const ECHO = ["aec.erle_db", "aec.double_talk_wer", "aec.speech_coverage_pct"];

/** Every metric that the results page shows for a group. */
export function shown(run: VoiceRun, group: string): string[] {
	if (group === "echo") return ECHO;
	const keys = run.groups[group].scenarios.flatMap((name) => {
		const { late, second, lost, also } = price(run, run.scenarios[name]);
		return [late, ...(second ? [second] : []), lost, ...also];
	});
	return [...new Set(keys)];
}

/** The notes that matter where a group's metrics are shown, or for one row of it. The rest are on the data page. */
export function notes(run: VoiceRun, group: string, shown: string[], adapter?: string) {
	return run.notes.filter(
		(note) =>
			(note.groups?.includes(group) || note.metrics?.some((key) => shown.includes(key))) &&
			(!adapter || !note.adapters || note.adapters.includes(adapter)),
	);
}

/** The group a scenario belongs to. */
export function groupOf(run: VoiceRun, scenario: string): string {
	const found = Object.entries(run.groups).find(([, group]) => group.scenarios.includes(scenario));
	if (!found) throw new Error(`${scenario} is in no group`);
	return found[0];
}

/** Format an axis end, without the zeros that a measurement would keep. */
export function tick(value: number, metric: Pick<Metric, "unit" | "better">): string {
	const text = format(value, metric);
	return text.includes(".") ? text.replace(/\.?0+(?=\D*$)/, "") : text;
}

/** Round up to a tidy end for an axis. */
export function tidy(top: number): number {
	const power = 10 ** Math.floor(Math.log10(top || 1));
	return power * ([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((step) => step * power >= top * 0.999) ?? 10);
}
