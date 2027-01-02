// What the Voice AI page draws: every test, and what the agent heard of one call over each protocol.

import { middle, type Recording, read } from "@/lib/evidence";
import { cell, choice, settings, type Test, tests, type VoiceRun } from "./run";

/** One stack stands for each protocol in the chart: what a browser ships, or the nearest to it. */
const LEADS = ["webrtc-chrome-default", "moq-js-direct", "ws-opus"];

export interface Column extends Test {
	/** Unique in the run, since one test can answer the questions of two groups. */
	id: string;
	label: string;
	/** The group of tests that it belongs to. */
	group: string;
}

/** Every test in the run's order, except that the control comes first. */
export function columns(run: VoiceRun): Column[] {
	const groups = Object.keys(run.groups).sort((a, b) => Number(b === "control") - Number(a === "control"));
	return groups.flatMap((group) =>
		tests(run, run.groups[group].scenarios).map((test) => ({
			...test,
			id: `${group}-${test.name}`,
			group,
			label: choice(run.scenarios[test.name]).replace("round trip", "RTT"),
		})),
	);
}

/** The tests whose sound says what happened: the caller talks, and nothing else does. */
export const spoken = (run: VoiceRun): Column[] =>
	columns(run).filter(({ name, group }) => group !== "echo" && run.scenarios[name].direction === "up");

export interface Take extends Recording {
	adapter: string;
	scenario: string;
	/** The max latency that was set, if the stack has one. */
	ms?: number;
}

/** One call of each lead at each of its max latencies, with the words its median says it got wrong. */
export function takes(run: VoiceRun, test: Test): Take[] {
	return LEADS.filter((id) => run.adapters[id]).flatMap((adapter) =>
		settings(run, adapter, test).flatMap(({ name: scenario, ms }) => {
			const path = cell(adapter, scenario);
			const found = run.cells[path];
			if (found?.status !== "ok") return [];
			const seed = middle(found.seeds, ["uplink.wer", "uplink.end_of_turn_ms"]);
			return [{ adapter, scenario, ms, cell: path, seed, file: "conversation.wav" }];
		}),
	);
}

/** When the network fails in one call, in seconds. A new address is a moment. */
export function outage(run: VoiceRun, { scenario, seed }: Take): { from: number; to: number } | undefined {
	const { links, seed_links: own } = run.scenarios[scenario];
	const { steps } = (own?.[seed] ?? links).up;
	const at = steps.findIndex((step) => step.loss_pct === 100 || step.new_address);
	if (at < 0) return;
	const { at_s: from, new_address: moved } = steps[at];
	const to = moved ? from + 0.12 : steps[at + 1]?.at_s;
	return to === undefined ? undefined : { from, to };
}

export interface Clip {
	seconds: number;
	/** Samples of what was said on the left, and of what arrived on the right. */
	sides: [said: Int16Array, heard: Int16Array];
	rate: number;
}

/** Parse a stereo WAV of 16-bit samples, the only kind that the runner writes. */
export function wav(file: Buffer): Clip {
	const tag = (at: number) => file.toString("latin1", at, at + 4);
	if (tag(0) !== "RIFF" || tag(8) !== "WAVE") throw new Error("not a WAV file");
	let format: { kind: number; channels: number; rate: number; bits: number } | undefined;
	for (let at = 12; at + 8 <= file.length; ) {
		const [name, size] = [tag(at), file.readUInt32LE(at + 4)];
		const body = at + 8;
		if (name === "fmt ")
			format = {
				kind: file.readUInt16LE(body),
				channels: file.readUInt16LE(body + 2),
				rate: file.readUInt32LE(body + 4),
				bits: file.readUInt16LE(body + 14),
			};
		if (name === "data") {
			if (format?.channels !== 2 || format.bits !== 16 || ![1, 0xfffe].includes(format.kind))
				throw new Error(`cannot read a WAV of ${JSON.stringify(format)}`);
			const count = Math.floor(Math.min(size, file.length - body) / 4);
			const sides = [0, 2].map((side) =>
				Int16Array.from({ length: count }, (_, i) => file.readInt16LE(body + 4 * i + side)),
			) as Clip["sides"];
			return { seconds: count / format.rate, sides, rate: format.rate };
		}
		at = body + size + (size % 2);
	}
	throw new Error("a WAV file without sound");
}

/** How loud one side is in each of `count` equal parts of `seconds`, as its mean energy. Past the end it is silent. */
export function loudness(samples: Int16Array, rate: number, seconds: number, count: number): number[] {
	const size = (seconds * rate) / count;
	return Array.from({ length: count }, (_, i) => {
		const part = samples.subarray(Math.floor(i * size), Math.floor((i + 1) * size));
		return part.length ? Math.sqrt(part.reduce((sum, sample) => sum + sample ** 2, 0) / part.length) : 0;
	});
}

/** Read a call. */
export const listen = (run: VoiceRun, take: Take): Clip => wav(read(run, take));

/** The recordings that the page draws. */
export const recordings = (run: VoiceRun): Recording[] => [
	...new Map(
		spoken(run)
			.flatMap((test) => takes(run, test))
			.map(({ cell, seed, file }) => [cell, { cell, seed, file }]),
	).values(),
];
