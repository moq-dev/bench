// What a Voice run holds, and how its tests and rows are named and ordered.

import type { Adapter, AnyRun, Link, Metric, Seed } from "@/lib/data";
import { format } from "@/lib/readout";
import { facts, resources } from "@/lib/views";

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
	decoder: string;
	/** Minimum playout floor applied by the stack, or null when not enforced. */
	min_latency_ms?: number | null;
	/** How long the stack may wait for late speech, or null when it has no such setting. */
	budget_ms: number | null;
	webrtc: Record<"red" | "inband_fec" | "dred" | "audio_nack", boolean> | null;
	/** The echo canceller that ran, as its row names it. */
	canceller: string;
	/** Where the reply was captured. `room` is the simulated one that echo tests play into. */
	presentation: Seed["presentation"] | "room";
	encoded_bytes: { up: number; down: number };
	impaired_bytes: number;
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
	placement?: "early" | "mid" | "end";
	rtt_ms?: number;
	/** The only metrics this test is scored on. */
	metrics: string[];
	links: { up: VoiceLink; down: VoiceLink };
}

export interface VoiceAdapter extends Adapter {
	codec: string;
	/** Whether the stack has a latency budget to set. One without is not in the tests that change it. */
	budgeted: boolean;
	/** What the stack does with the budget. */
	budget: string;
}

export interface VoiceRun extends AnyRun<VoiceSeed> {
	/** The sentence every caller says. `key` lists the words that carry its facts. A preview of echo alone has no `seconds`. */
	caller: { text: string; words: string[]; key: number[]; seconds: number | null };
	reply: { seconds: number; speed: number };
	groups: Record<string, { label: string; about: string; scenarios: string[] }>;
	scenarios: Record<string, VoiceScenario>;
	adapters: Record<string, VoiceAdapter>;
	/** What is not equal between rows: in some groups of tests, or wherever some metrics are. Without `adapters` it is about every row. */
	notes: { about: string; groups?: string[]; metrics?: string[]; adapters?: string[]; url?: string }[];
}

/** A cell's key in `run.cells`, which is also its evidence folder. */
export const cell = (adapter: string, scenario: string) => `${adapter}/${scenario}/sender`;
export const page = (scenario: string, adapter?: string) => `/voice/${scenario}/${adapter ? `${adapter}/` : ""}`;

/** Every metric in reading order. Lateness comes before words, so no page leads with the score that waiting wins. */
export const TABLES = [
	{
		label: "Caller to agent",
		keys: [
			"uplink.end_of_turn_ms",
			"uplink.trailing_lost_ms",
			"uplink.wer",
			"uplink.speech_coverage_pct",
			"uplink.entity_accuracy_pct",
			"uplink.intelligible_turn_pct",
			"uplink.first_heard_ms",
			"uplink.rebind_words_lost",
			"uplink.rebind_wer",
			"uplink.silence_pct",
			"uplink.underruns",
			"uplink.audio_coverage_pct",
			"uplink.clicks",
			"uplink.buzz_ms",
			"uplink.true_peak_dbtp",
			"uplink.clipped_samples",
			"uplink.loudness_lufs",
			"uplink.dnsmos_sig",
			"uplink.dnsmos_bak",
			"uplink.dnsmos_ovr",
		],
	},
	{
		label: "Agent to caller",
		keys: [
			"downlink.ttfa_ms",
			"downlink.latency_ms.p50",
			"downlink.latency_ms.p95",
			"downlink.latency_ms.p99",
			"downlink.speech_coverage_pct",
			"downlink.audio_coverage_pct",
			"downlink.silence_pct",
			"downlink.underruns",
			"downlink.visqol_mos",
			"downlink.clicks",
			"downlink.buzz_ms",
			"downlink.true_peak_dbtp",
			"downlink.clipped_samples",
			"downlink.loudness_lufs",
			"downlink.dnsmos_sig",
			"downlink.dnsmos_bak",
			"downlink.dnsmos_ovr",
			"downlink.barge_in_stop_ms",
			"downlink.barge_in_post_stop_leak_ms",
			"downlink.post_interrupt_wire_bytes",
			"downlink.post_interrupt_tail_wire_bytes",
		],
	},
	{
		label: "Echo, while both talk",
		keys: [
			"aec.erle_db",
			"aec.aecmos_echo",
			"aec.aecmos_deg",
			"aec.false_barge_in_rate_pct",
			"aec.double_talk_wer",
			"aec.entity_accuracy_pct",
			"aec.speech_coverage_pct",
		],
	},
	resources("caller", "agent", "server"),
];

/** The tables with only the metrics someone scored. */
export function tables(scored: string[]) {
	return TABLES.map((table) => ({ ...table, keys: table.keys.filter((key) => scored.includes(key)) })).filter(
		(table) => table.keys.length,
	);
}

/** Name an echo canceller. Rows without one say so in different ways. */
export function canceller(mode: string): string {
	if (["none", "off", "browser-baseline"].includes(mode)) return "no canceller";
	return mode === "browser-default" || mode.startsWith("libwebrtc-aec3 ") ? "Chromium AEC3" : mode;
}

/** Say a short time the way people do. */
export const time = (ms: number) => (ms < 1000 ? `${ms} ms` : `${ms / 1000} s`);

/** Say how long a test's dropout is and where in the sentence it falls, short enough for a phone. */
export const dropout = ({ blackout_ms = 0, placement = "mid" }: VoiceScenario) =>
	`${time(blackout_ms)}, ${{ early: "start", mid: "middle", end: "end" }[placement]}`;

/** What sets tests of one kind apart. */
const AXES: { label: string; of: (scenario: VoiceScenario) => string | undefined }[] = [
	{ label: "Dropout", of: ({ blackout_ms: gone }) => (gone ? time(gone) : undefined) },
	{ label: "Where", of: ({ placement }) => placement && { early: "Start", mid: "Middle", end: "End" }[placement] },
	{ label: "Round trip", of: ({ rtt_ms: rtt }) => (rtt ? `${rtt} ms` : undefined) },
	{ label: "Agent waits up to", of: ({ budget_ms }) => time(budget_ms) },
];

export interface Picker {
	label: string;
	options: string[];
}

/** The choices that lead to each of these tests. One choice per test when nothing but the name differs. */
export function pickers(run: VoiceRun, names: string[]): { pickers: Picker[]; choices: Record<string, string[]> } {
	const axes = AXES.map(({ label, of }) => ({ label, values: names.map((name) => of(run.scenarios[name])) })).filter(
		({ values }) => new Set(values).size > 1,
	);
	const picks = axes.length ? axes : [{ label: "Test", values: names.map((name) => run.scenarios[name].label) }];
	return {
		pickers:
			names.length > 1
				? picks.map(({ label, values }) => ({ label, options: [...new Set(values.map((value) => value ?? ""))] }))
				: [],
		choices: Object.fromEntries(names.map((name, i) => [name, picks.map(({ values }) => values[i] ?? "")])),
	};
}

/** Say what a test does to the impaired direction in a few short facts. */
export function conditions(scenario: VoiceScenario): string[] {
	const link = scenario.links[scenario.direction];
	const found = facts(link);
	link.steps.forEach((step, i) => {
		const next = link.steps[i + 1];
		if (step.loss_pct > (link.steps[i - 1]?.loss_pct ?? link.loss_pct))
			found.push(`${step.loss_pct}% loss from ${step.at_s} s${next ? ` to ${next.at_s} s` : ""}`);
		if (step.new_address) found.push(`New address at ${step.at_s} s`);
	});
	return found;
}

/** The metrics that the results page shows for a group. The caller's own side is what every other test is about. */
export function shown(run: VoiceRun, group: string): string[] {
	const side = { reply: "downlink.", "barge-in": "downlink.", echo: "aec." }[group] ?? "uplink.";
	return run.scenarios[run.groups[group].scenarios[0]].metrics.filter((key) => key.startsWith(side));
}

/** The notes that matter where a group's metrics are shown, or for one row of it. The rest are on the data page. */
export function notes(run: VoiceRun, group: string, shown: string[], adapter?: string) {
	return run.notes.filter(
		(note) =>
			(note.groups?.includes(group) || note.metrics?.some((key) => shown.includes(key))) &&
			(!adapter || !note.adapters || note.adapters.includes(adapter)),
	);
}

/** The group a test belongs to. A dropout that the budget chart also shows belongs with the dropouts, which come first. */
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
