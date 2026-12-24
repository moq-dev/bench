// Turns a cell into text. A score that covers only what arrived can be read only together with
// what did not, because `readout` is the only way to get one and it always returns both.

import type { Cell, Metric, Run, Spread } from "./data";

export interface Value {
	key: string;
	label: string;
	short: string;
	/** The median, or why there is none. */
	text: string;
	/** Lowest to highest seed, or an empty string when some seed measured nothing. */
	range: string;
	/** The interquartile range, or an empty string like `range`. */
	iqr: string;
	/** Seeds in order, with unmeasured ones spelled out. */
	seeds: string[];
	spread: Spread | null;
}

export interface Readout extends Value {
	/** Everything that must appear beside this value. */
	paired: Value[];
}

const MINUS = "\u2212";

/** Format one number with its unit, keeping enough digits to tell seeds apart. */
export function format(value: number, metric: Pick<Metric, "unit" | "better" | "scale">, unit = true): string {
	let [number, suffix] = [value, metric.unit];
	if (suffix === "ms" && Math.abs(value) >= 1000) [number, suffix] = [value / 1000, "s"];
	const digits =
		suffix === "ms" || (!metric.unit && !metric.scale && Number.isInteger(number))
			? 0
			: suffix === "MOS" || (suffix === "s" && Math.abs(number) < 9.995)
				? 2
				: Math.abs(number) >= 99.95 || number === 0
					? 0
					: 1;
	let text = Math.abs(number).toFixed(digits);
	// Never round a shortfall up to a perfect score.
	if (suffix === "%" && Math.abs(number) < 100 && Number(text) === 100) text = "99.9";
	if (suffix === "%" && number !== 0 && Number(text) === 0) return "<0.1%";
	const sign = Number(text) === 0 ? "" : number < 0 ? MINUS : metric.better === "zero" ? "+" : "";
	const gap = suffix === "%" ? "" : "\u00a0";
	return `${sign}${text}${unit && suffix ? gap + suffix : ""}`;
}

/** Format two ends of a range, naming the unit once unless one end is in ms and the other in s. */
export function between(low: number, high: number, metric: Pick<Metric, "unit" | "better" | "scale">): string {
	const mixed = metric.unit === "ms" && Math.abs(low) >= 1000 !== Math.abs(high) >= 1000;
	return `${format(low, metric, mixed)} to ${format(high, metric)}`;
}

/** What an unmeasured value means for this metric. */
export function absent(key: string): string {
	return key === "startup.time_to_720p_ms" ? "never" : "none";
}

function value(run: Run, cell: Extract<Cell, { status: "ok" }>, key: string): Value {
	const metric = run.metrics[key];
	const spread = cell.summary[key];
	const seeds = Object.values(cell.seeds).map((seed) => seed.metrics[key]);
	const lost = seeds.filter((seed) => seed === null).length;
	const same = spread && format(spread.min, metric) === format(spread.max, metric);
	return {
		key,
		label: metric.label,
		short: metric.short ?? "",
		text: spread
			? format(spread.median, metric)
			: lost === seeds.length
				? absent(key)
				: `${lost} of ${seeds.length} ${absent(key)}`,
		range: !spread ? "" : same ? `all ${seeds.length} seeds` : between(spread.min, spread.max, metric),
		iqr: spread ? format(spread.iqr, { ...metric, better: "lower" }) : "",
		seeds: seeds.map((seed) => (seed === null ? absent(key) : format(seed, metric))),
		spread,
	};
}

/** The metrics that must be shown wherever this one is. */
export function pairs(metrics: Run["metrics"], key: string): string[] {
	return metrics[key].with ?? [];
}

/** Read one metric of a measured cell, with every metric that must be shown beside it. */
export function readout(run: Run, cell: Extract<Cell, { status: "ok" }>, key: string): Readout {
	return { ...value(run, cell, key), paired: pairs(run.metrics, key).map((other) => value(run, cell, other)) };
}

/** What a cell without numbers says. */
export const GAPS = { missing: "not run", void: "void", failed: "failed" } as const;
