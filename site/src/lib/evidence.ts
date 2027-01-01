// The recordings that pages are drawn from. They sit beside run.json, as in the bucket, and a build needs them all.

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { AnyRun, Cell, Seed } from "./data";

/** One file of one call. */
export interface Recording {
	/** The cell's key in `run.cells`. */
	cell: string;
	seed: number;
	file: string;
}

/** Where a recording is, in both the bucket and a data folder. */
export const where = (run: Pick<AnyRun, "base">, { cell, seed, file }: Recording) =>
	`${run.base.replace(/^\//, "")}${cell}/${seed}/${file}`;

/** Read a recording. A page must never draw a call it has not seen. */
export function read(run: Pick<AnyRun, "base">, recording: Recording): Buffer {
	const path = where(run, recording);
	const root = process.env.BENCH_DATA ?? "";
	if (!existsSync(join(root, path)))
		throw new Error(`no ${path} in ${root}. Fetch what the pages draw with \`bun run evidence\``);
	return readFileSync(join(root, path));
}

type Measured<S> = Extract<Cell<S>, { status: "ok" }>;

/** The seed whose call stands for a cell: the middle one by the first of these metrics, then by the next where they tie. A null sorts last. */
export function middle(seeds: Measured<Pick<Seed, "metrics">>["seeds"], keys: string[]): number {
	const value = (seed: string, key: string) => seeds[seed].metrics[key] ?? Number.POSITIVE_INFINITY;
	const order = Object.keys(seeds).sort((a, b) => {
		const key = keys.find((key) => value(a, key) !== value(b, key));
		return key ? value(a, key) - value(b, key) : 0;
	});
	return Number(order[Math.floor(order.length / 2)]);
}

/** One call of a cell as a cell of its own, so that what is said beside a recording is about that recording. */
export function alone<S extends Pick<Seed, "metrics">, C extends Measured<S>>(cell: C, seed: number): C {
	const { metrics } = cell.seeds[seed];
	const summary = Object.keys(cell.summary).map((key) => {
		const value = metrics[key];
		return [key, value === null ? null : { median: value, iqr: 0, min: value, max: value }];
	});
	return { ...cell, seeds: { [seed]: cell.seeds[seed] }, summary: Object.fromEntries(summary) };
}
