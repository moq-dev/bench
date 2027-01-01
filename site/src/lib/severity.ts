// How much of the picture, sound or speech is missing, for faces and colors. Delay, sharpness and wrong words are
// trade-offs with no line between good and bad, so they have no scale here and are never colored.

import type { AnyRun, Cell, Seed } from "./data";
import { beside, readout } from "./readout";

/** Good, fair, bad or broken. */
export type Tone = 0 | 1 | 2 | 3;

const HEARD = [98, 90, 75];

/** The last value of each tone before the next one. They fall where more is better. */
const EDGES: Record<string, number[]> = {
	"video.freeze_pct": [2, 10, 25],
	"video.frames_received_pct": HEARD,
	"audio.audio_coverage_pct": [99, 95, 90],
	"audio.silence_pct": [1, 5, 10],
	"uplink.speech_coverage_pct": HEARD,
	// A quarter of a second is a short word.
	"uplink.trailing_lost_ms": [100, 250, 500],
	"downlink.speech_coverage_pct": HEARD,
	"downlink.audio_coverage_pct": HEARD,
	"aec.speech_coverage_pct": HEARD,
};

/** Judge one value by itself. One that was never measured is broken. */
export function judge(key: string, value: number | null | undefined): Tone {
	const edges = EDGES[key];
	if (!edges) throw new Error(`no scale says how bad ${key} is`);
	if (value === null || value === undefined) return 3;
	const falls = edges[0] > edges[2];
	return edges.filter((edge) => (falls ? value < edge : value > edge)).length as Tone;
}

type Measured = Extract<Cell<Pick<Seed, "metrics">>, { status: "ok" }>;

/** What is missing from a number besides what the run pairs with it: silence is part of sound, and a turn or a reply is late without its lost words. */
const MORE: Record<string, string[]> = {
	"audio.audio_coverage_pct": ["audio.silence_pct"],
	"uplink.speech_coverage_pct": ["uplink.trailing_lost_ms"],
	"uplink.end_of_turn_ms": ["uplink.speech_coverage_pct", "uplink.trailing_lost_ms"],
	"downlink.ttfa_ms": ["downlink.speech_coverage_pct"],
	"downlink.added_delay_ms": ["downlink.speech_coverage_pct"],
	"downlink.latency_ms.p95": ["downlink.speech_coverage_pct"],
};

/** The completeness metrics that go with this one. */
export function companions(run: Pick<AnyRun, "metrics">, key: string): string[] {
	const paired = new Set([...(run.metrics[key].with ?? []), ...(MORE[key] ?? [])]);
	return [...paired].filter((other) => other in EDGES && run.metrics[other]);
}

/**
 * Judge a cell's median by one completeness metric and the others that go with it. A trade-off has no tone, unless it
 * was never measured, such as the end of a turn that never came: that is an outage.
 */
export function severity(run: Pick<AnyRun, "metrics">, cell: Measured, key: string): Tone | undefined {
	if (!cell.summary[key]) return 3;
	if (!(key in EDGES)) return undefined;
	return Math.max(...[key, ...companions(run, key)].map((each) => judge(each, cell.summary[each]?.median))) as Tone;
}

/** What to print beside a number. */
export interface Aside {
	text: string;
	/** How bad it is, if it says what is missing. */
	tone?: Tone;
}

/** What is missing from a number, in whole percents where there are many. */
export function shortfalls(run: Pick<AnyRun, "metrics">, cell: Measured, key: string): Aside[] {
	return companions(run, key)
		.map((other) => ({ other, tone: judge(other, cell.summary[other]?.median) }))
		.filter(({ tone }) => tone > 0)
		.map(({ other, tone }) => ({
			text: beside(readout(run, cell, other)).replace(/^\d{2,}\.\d+(?=%)/, (number) =>
				String(Math.round(Number(number))),
			),
			tone,
		}));
}
