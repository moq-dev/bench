// A row's history across runs, and where its line must break.

import type { AnyRun, Metric, Mode } from "./data";
import { pairs } from "./readout";

/** Median, lowest and highest seed, or null when some seed measured nothing. */
export type Mark = [median: number, low: number, high: number] | null;

export interface Point {
	run_id: string;
	at: string;
	epoch: number;
	schema_version: number;
	/** Why there are no values, or null. */
	gap: "missing" | "void" | "failed" | null;
	/** Only the metrics this run's schema has. */
	values: Record<string, Mark>;
}

/** One network's history, oldest first: direction, then transport. */
export type History = Record<Mode, Record<string, Point[]>>;

/** Collect one network's cells from every run. A cell's path is its stack, then the network, then its direction. */
export function history(runs: AnyRun[], network: string): History {
	const found: History = { sender: {}, receiver: {} };
	for (const run of [...runs].reverse()) {
		for (const [path, cell] of Object.entries(run.cells)) {
			const parts = path.split("/");
			const [adapter, mode] = [parts[0], parts.at(-1) as Mode];
			if (parts.slice(1, -1).join("/") !== network) continue;
			const values: Record<string, Mark> = {};
			if (cell.status === "ok") {
				for (const [key, spread] of Object.entries(cell.summary)) {
					values[key] =
						spread && ([spread.median, spread.min, spread.max].map((value) => Number(value.toPrecision(6))) as Mark);
				}
			}
			found[mode][adapter] ??= [];
			found[mode][adapter].push({
				run_id: run.run_id,
				at: run.started_at,
				epoch: run.epoch,
				schema_version: run.schema_version,
				gap: cell.status === "ok" ? null : cell.status,
				values,
			});
		}
	}
	return found;
}

/** Split points wherever the rules changed. Numbers from different epochs or schemas never share a line. */
export function segments(points: Point[]): Point[][] {
	const found: Point[][] = [];
	for (const point of points) {
		const last = found.at(-1)?.at(-1);
		if (last && last.epoch === point.epoch && last.schema_version === point.schema_version) found.at(-1)?.push(point);
		else found.push([point]);
	}
	return found;
}

/** The stretches of one segment that a line may join: neighbors that both measured the metric. */
export function strokes(segment: Point[], key: string): { point: Point; mark: NonNullable<Mark> }[][] {
	const found: { point: Point; mark: NonNullable<Mark> }[][] = [[]];
	for (const point of segment) {
		const mark = point.values[key];
		if (mark) found.at(-1)?.push({ point, mark });
		else if (found.at(-1)?.length) found.push([]);
	}
	return found.filter((stroke) => stroke.length);
}

/** What to draw for a metric: itself, then everything it must appear with. */
export function lanes(metrics: Record<string, Metric>, key: string): string[] {
	return [key, ...pairs(metrics, key)];
}
