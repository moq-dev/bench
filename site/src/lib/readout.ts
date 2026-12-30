// Turns a cell into text. A score that covers only what arrived can be read only together with
// what did not, because `readout` is the only way to get one and it always returns both.

import type { AnyRun, Measured, Metric, Seed, Spread } from "./data";

type Scored = Measured<Pick<Seed, "metrics">>;
type Labels = Pick<AnyRun, "metrics">;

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
	if (suffix === "bps") [number, suffix] = value >= 1e6 ? [value / 1e6, "Mbps"] : [value / 1000, "kbps"];
	if (suffix === "ratio") [number, suffix] = [100 * value, "%"];
	if (suffix === "bytes") [number, suffix] = [value / 1000, "kB"];
	const level = suffix === "dBTP" || suffix === "LUFS";
	const digits =
		suffix === "ms" || suffix === "kbps" || (!metric.unit && !metric.scale && Number.isInteger(number))
			? 0
			: suffix === "cores" || suffix === "MOS" || (suffix === "s" && Math.abs(number) < 9.995)
				? 2
				: !level && (Math.abs(number) >= 99.95 || number === 0)
					? 0
					: 1;
	let text = Math.abs(number).toFixed(digits);
	// Never round a shortfall up to a perfect score.
	if (suffix === "%" && Math.abs(number) < 100 && Number(text) === 100) text = "99.9";
	if (suffix === "%" && number !== 0 && Number(text) === 0) return "<0.1%";
	if (suffix === "cores" && number > 0 && Number(text) === 0) text = "<0.01";
	if (suffix === "cores" && text === "1.00") suffix = "core";
	const sign = Number(text) === 0 ? "" : number < 0 ? MINUS : metric.better === "zero" || level ? "+" : "";
	const gap = suffix === "%" ? "" : "\u00a0";
	return `${sign}${text}${unit && suffix ? gap + suffix : ""}`;
}

/** Omit the server on direct calls, where neither value was measured. */
export function resourceFacts(run: Labels, seed: Pick<Seed, "metrics">): [string, string][] {
	const facts: [string, string][] = [];
	for (const [key, metric] of Object.entries(run.metrics)) {
		const value = seed.metrics[key];
		if (key.startsWith("resources.") && value !== null) facts.push([metric.label, format(value, metric)]);
	}
	return facts;
}

/** Where a unit gives way to the next one up. */
const STEPS: Record<string, number> = { ms: 1000, bps: 1e6 };

/** Format two ends of a range, naming the unit once unless each end has its own. */
export function between(low: number, high: number, metric: Pick<Metric, "unit" | "better" | "scale">): string {
	const step = STEPS[metric.unit] ?? Number.POSITIVE_INFINITY;
	const mixed = Math.abs(low) >= step !== Math.abs(high) >= step;
	return `${format(low, metric, mixed)} to ${format(high, metric)}`;
}

/** Startup and voice moments that did not come. "None" would read as no delay at all. */
const NEVER =
	/^(startup\.time_to_720p|uplink\.(first_heard|end_of_turn|speech_arrived)|downlink\.(ttfa|added_delay|latency))_ms/;

/** Recovery was not observed, which includes a missing baseline and a window that ran out. */
const NOT_OBSERVED = /^video\.recovery\.time_to_(720p|latency)_ms$/;

/** What an unmeasured value means for this metric. */
export function absent(key: string, metric?: Pick<Metric, "unavailable">): string {
	if (metric?.unavailable) return "unavailable";
	if (key === "uplink.end_of_turn_ms" || key === "uplink.speech_arrived_ms") return "cut short";
	if (key === "video.cadence_jitter_ms") return "too few frames";
	if (key.startsWith("av_sync.")) return "no pairs";
	if (NOT_OBSERVED.test(key)) return "not observed";
	return NEVER.test(key) ? "never" : "none";
}

/** Say a value in a few words beside another one, or one of its seeds. Nothing that never came was "never late". */
export function beside({ text, short }: Value, one = text): string {
	if (one.endsWith("cut short")) return one;
	const words = one.endsWith("never") ? "arrived" : one === "1" ? short.replace(/s$/, "") : short;
	return `${one} ${words}`.trim();
}

function value(run: Labels, cell: Scored, key: string): Value {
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
				? absent(key, metric)
				: `${lost} of ${seeds.length} ${absent(key, metric)}`,
		range: !spread
			? ""
			: same
				? seeds.length === 1
					? "1 seed"
					: `all ${seeds.length} seeds`
				: between(spread.min, spread.max, metric),
		iqr: spread ? format(spread.iqr, { ...metric, better: "lower" }) : "",
		seeds: seeds.map((seed) => (seed === null ? absent(key, metric) : format(seed, metric))),
		spread,
	};
}

/** The metrics that must be shown wherever this one is. */
export function pairs(metrics: Labels["metrics"], key: string): string[] {
	return metrics[key].with ?? [];
}

/** Read one metric of a measured cell, with every metric that must be shown beside it. */
export function readout(run: Labels, cell: Scored, key: string): Readout {
	return { ...value(run, cell, key), paired: pairs(run.metrics, key).map((other) => value(run, cell, other)) };
}

/** What a cell without numbers says. */
export const GAPS = { missing: "not run", void: "void", failed: "failed" } as const;
