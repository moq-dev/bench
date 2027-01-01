// How bad a number is, for faces and colors. A score is never shown as better than what it leaves out: a sharp
// picture that mostly froze is as bad as the freeze.

import type { AnyRun, Cell, Seed } from "./data";
import { beside, readout } from "./readout";

/** Good, fair, bad or broken. */
export type Tone = 0 | 1 | 2 | 3;

/** Delay that nobody notices, that people talk over, and that ends a conversation. ITU-T G.114 sets the first two. */
const DELAY = [150, 400, 1000];
const WRONG = [0, 0.1, 0.25];
const HEARD = [98, 90, 75];

/** The last value of each tone before the next one. They fall where more is better. */
const EDGES: Record<string, number[]> = {
	"video.freeze_pct": [2, 10, 25],
	"video.frames_received_pct": HEARD,
	"video.latency_ms.p95": DELAY,
	"video.vmaf.mean": [90, 75, 55],
	"audio.audio_coverage_pct": [99, 95, 90],
	"audio.silence_pct": [1, 5, 10],
	"uplink.wer": WRONG,
	"uplink.end_of_turn_ms": DELAY,
	"uplink.speech_coverage_pct": HEARD,
	// A quarter of a second is a short word.
	"uplink.trailing_lost_ms": [100, 250, 500],
	"downlink.ttfa_ms": DELAY,
	"downlink.added_delay_ms": DELAY,
	"downlink.latency_ms.p95": DELAY,
	"downlink.speech_coverage_pct": HEARD,
	"downlink.audio_coverage_pct": HEARD,
	"aec.double_talk_wer": WRONG,
	"aec.speech_coverage_pct": HEARD,
};

/** What says how much of the picture, sound or speech came at all. */
const WHOLE = [
	"video.frames_received_pct",
	"video.freeze_pct",
	"audio.audio_coverage_pct",
	"audio.silence_pct",
	"uplink.speech_coverage_pct",
	"uplink.trailing_lost_ms",
	"downlink.speech_coverage_pct",
	"downlink.audio_coverage_pct",
	"aec.speech_coverage_pct",
];

/** Judge one value by itself. One that was never measured, such as the end of a turn that never came, is broken. */
export function judge(key: string, value: number | null | undefined): Tone {
	const edges = EDGES[key];
	if (!edges) throw new Error(`no scale says how bad ${key} is`);
	if (value === null || value === undefined) return 3;
	const falls = edges[0] > edges[2];
	return edges.filter((edge) => (falls ? value < edge : value > edge)).length as Tone;
}

type Measured = Extract<Cell<Pick<Seed, "metrics">>, { status: "ok" }>;

/** What counts against a number besides what the run pairs with it: silence is part of sound, and a reply is late without its lost words. */
const MORE: Record<string, string[]> = {
	"audio.audio_coverage_pct": ["audio.silence_pct"],
	"downlink.ttfa_ms": ["downlink.speech_coverage_pct"],
	"downlink.added_delay_ms": ["downlink.speech_coverage_pct"],
	"downlink.latency_ms.p95": ["downlink.speech_coverage_pct"],
};

/** The completeness metrics that go with this one. */
export function companions(run: Pick<AnyRun, "metrics">, key: string): string[] {
	const paired = new Set([...(run.metrics[key].with ?? []), ...(MORE[key] ?? [])]);
	return [...paired].filter((other) => WHOLE.includes(other) && run.metrics[other]);
}

/** Judge a cell's median by one metric, and by everything that metric does not cover. */
export function severity(run: Pick<AnyRun, "metrics">, cell: Measured, key: string): Tone {
	const tones = [key, ...companions(run, key)].map((each) => judge(each, cell.summary[each]?.median));
	return Math.max(...tones) as Tone;
}

/** What to print beside a number because it is missing from it, in whole percents where there are many. */
export function shortfalls(run: Pick<AnyRun, "metrics">, cell: Measured, key: string): string[] {
	return companions(run, key)
		.filter((other) => judge(other, cell.summary[other]?.median) > 0)
		.map((other) => beside(readout(run, cell, other)))
		.map((text) => text.replace(/^\d{2,}\.\d+(?=%)/, (number) => String(Math.round(Number(number)))));
}
