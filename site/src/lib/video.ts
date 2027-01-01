// What the Video page draws: every network, and what one call of each stack looked like on it.

import { type Cell, type CellRef, type Mode, type Run, ref, type Scenario } from "./data";
import { middle, type Recording, read } from "./evidence";
import type { Stretch } from "./pen";
import { begin, finish, holds, parse, type Row, sizes } from "./timeline";
import { media } from "./views";

export interface Network {
	/** The key in `run.scenarios`. */
	id: string;
	scenario: Scenario;
}

/** Every network of every suite, in the run's order. */
export const networks = (run: Run): Network[] =>
	Object.entries(run.suites).flatMap(([suite, { scenarios }]) =>
		scenarios.map((name) => ({ id: `${suite}/${name}`, scenario: run.scenarios[`${suite}/${name}`] })),
	);

/** When the network gets worse for a while, in seconds. */
export function squeeze(scenario: Scenario): { from: number; to: number } | undefined {
	const { steps, cross_traffic: rival, bits_per_second: start } = media(scenario);
	if (rival) return { from: rival.start_s, to: rival.stop_s };
	const fall = steps.findIndex((step, i) => step.bits_per_second < (steps[i - 1]?.bits_per_second ?? start ?? 0));
	if (fall < 0) return;
	const back = steps.slice(fall + 1).find((step) => step.bits_per_second > steps[fall].bits_per_second);
	return { from: steps[fall].at_s, to: back?.at_s ?? scenario.duration_s };
}

/** Where a stack was measured with the trouble this way. A direct call ran one way, which stands for both. */
export function measured(run: Run, adapter: string, network: string, mode: Mode): CellRef | undefined {
	const own = `${adapter}/${network}/${mode}`;
	if (run.cells[own]) return ref(own);
	const other = `${adapter}/${network}/${mode === "sender" ? "receiver" : "sender"}`;
	// A stack that only plays has nothing to say about sending.
	return run.cells[other] && run.adapters[adapter].topology !== "playback-relay" ? ref(other) : undefined;
}

/** The call that is drawn for a cell: the one that froze as long as its median says. */
export function call(path: string, cell: Extract<Cell, { status: "ok" }>): Recording {
	const seed = middle(cell.seeds, ["video.freeze_pct", "video.latency_ms.p95"]);
	return { cell: path, seed, file: "timeline.jsonl" };
}

/** What was on screen from the first scored moment to the last: the size of a moving picture, or nothing new. In seconds. */
export function stretches(rows: Row[], warmup: number, duration: number): Stretch[] {
	const [start, end] = [begin(rows, warmup), finish(rows, duration)];
	const still = holds(rows, start, end);
	const moving = [start, ...still.map(({ to }) => to)].map((from, i) => ({ from, to: still[i]?.from ?? end }));
	const shown = sizes(rows, end).flatMap(({ from, to, height }, i) =>
		moving.map((span) => ({
			// A wait for the first picture that is too short to be a freeze belongs to that picture.
			from: i ? Math.max(from, span.from) : span.from,
			to: Math.min(to, span.to),
			size: Math.min(1, height / 720),
		})),
	);
	const frozen = still.map((span) => ({ ...span, size: null }));
	return [...shown, ...frozen].filter(({ from, to }) => to > from).sort((a, b) => a.from - b.from);
}

/** Read what a cell's call looked like. */
export function watch(run: Run, path: string, cell: Extract<Cell, { status: "ok" }>): Stretch[] {
	const [, suite, name] = path.split("/");
	const rows = parse(read(run, call(path, cell)).toString(), run.warmup_s);
	return stretches(rows, run.warmup_s, run.scenarios[`${suite}/${name}`].duration_s);
}

/** The recordings that the page draws. */
export const recordings = (run: Run): Recording[] =>
	Object.entries(run.cells).flatMap(([path, cell]) => (cell.status === "ok" ? [call(path, cell)] : []));
