// Reads one seed's timeline.jsonl. Times are in seconds from the first scored moment.

const FRAME_S = 1 / 30;
const FREEZE_S = Math.max(3 * FRAME_S, FRAME_S + 0.15);
const ISOLATED_S = 0.25;

/** Whether a point is the complete segment between two long gaps. */
export const isolated = (previous: number | undefined, at: number, next?: number) => {
	const before = previous === undefined || at - previous >= ISOLATED_S;
	const after = next === undefined ? previous === undefined || at - previous >= ISOLATED_S : next - at >= ISOLATED_S;
	return before && after;
};

export interface Row {
	at: number;
	/** Delays in milliseconds, or null when the frame or its sound could not be matched. */
	video: number | null;
	audio: number | null;
	sync: number | null;
	/** Whether this frame moved the picture forward. */
	fresh: boolean;
	/** Whether the frame is scored, rather than part of the warmup. */
	steady: boolean;
	size: string;
	height: number;
}

export interface Span {
	from: number;
	to: number;
}

const maybe = (value: unknown) => value === null || typeof value === "number";

/** Where scoring starts: when the first scored picture was due, which a queue from the warmup must not push back. */
export function begin(rows: Row[], warmup: number): number {
	const fresh = rows.filter((row) => row.fresh);
	const first = (fresh.find((row) => row.steady) ?? fresh.at(-1))?.video ?? 0;
	return (warmup ? Math.min(first, fresh.findLast((row) => row.at <= 0)?.video ?? 0) : first) / 1000;
}

/** Where scoring ends: after the last new picture's delay, so a missing tail counts as frozen. */
export function finish(rows: Row[], duration: number): number {
	return duration + (rows.findLast((row) => row.fresh)?.video ?? 0) / 1000;
}

/** Parse the file, refusing rows that do not have the fields this chart draws. */
export function parse(text: string, warmup: number): Row[] {
	return text
		.trim()
		.split("\n")
		.filter(Boolean)
		.map((line, i) => {
			const row = JSON.parse(line);
			if (
				typeof row.capture_ms !== "number" ||
				typeof row.fresh !== "boolean" ||
				typeof row.phase !== "string" ||
				!maybe(row.latency_ms) ||
				!maybe(row.lip_sync_ms)
			) {
				throw new Error(`timeline row ${i} has an unknown shape`);
			}
			return {
				at: row.capture_ms / 1000 - warmup,
				video: row.latency_ms,
				sync: row.lip_sync_ms,
				audio: row.latency_ms === null || row.lip_sync_ms === null ? null : row.latency_ms + row.lip_sync_ms,
				fresh: row.fresh,
				steady: row.phase === "steady",
				size: `${row.width}\u00d7${row.height}`,
				height: row.height,
			};
		});
}

/** Every moment the picture stood still past the next frame's due time, as the grader counts it. */
export function holds(rows: Row[], start: number, end: number): Span[] {
	const changes = [start - FRAME_S, ...rows.filter((row) => row.fresh).map((row) => row.at), end];
	const still: Span[] = [];
	for (let i = 1; i < changes.length; i++) {
		const gap = changes[i] - changes[i - 1];
		// Match the grader's rounding to nine decimal places in milliseconds.
		if (Math.round(gap * 1e12) < Math.round(FREEZE_S * 1e12)) continue;
		const from = Math.max(start, changes[i - 1] + FRAME_S);
		if (changes[i] > from) still.push({ from, to: changes[i] });
	}
	return still;
}

/** Stretches of one picture size. */
export function sizes(rows: Row[], end: number): (Span & { size: string; height: number })[] {
	const found: (Span & { size: string; height: number })[] = [];
	for (const { at, size, height } of rows) {
		const last = found.at(-1);
		if (last?.size === size) continue;
		if (last) last.to = at;
		found.push({ from: at, to: end, size, height });
	}
	return found;
}

export interface Second {
	at: number;
	frames: number;
	video: number | null;
	audio: number | null;
	sync: number | null;
	frozen: number;
	size: string;
}

const middle = (values: (number | null)[]) => {
	const sorted = values.filter((value) => value !== null).sort((a, b) => a - b);
	return sorted.length ? sorted[Math.floor(sorted.length / 2)] : null;
};

/** The same data as a table: new frames, median delays and frozen time for each second. */
export function seconds(rows: Row[], start: number, end: number): Second[] {
	const still = holds(rows, start, end);
	return Array.from({ length: Math.ceil(end - start) }, (_, i) => {
		const at = start + i;
		const inside = rows.filter((row) => row.at >= at && row.at < at + 1);
		const fresh = inside.filter((row) => row.fresh);
		return {
			at,
			frames: fresh.length,
			video: middle(fresh.map((row) => row.video)),
			audio: middle(fresh.map((row) => row.audio)),
			sync: middle(fresh.map((row) => row.sync)),
			frozen: still.reduce((sum, { from, to }) => sum + Math.max(0, Math.min(to, at + 1) - Math.max(from, at)), 0),
			size: inside.at(-1)?.size ?? "",
		};
	});
}

export interface Interval extends Span {
	bps: number;
	drops: number;
}

/** Differences of cumulative counters, divided by elapsed time on the capture clock. */
export function wire(text: string, warmup: number, direction: "up" | "down"): Interval[] {
	const samples = text
		.trim()
		.split("\n")
		.map((line) => {
			const row = JSON.parse(line);
			const { bytes, drops } = row[direction];
			if (
				!Number.isFinite(row.time_ms) ||
				!Number.isSafeInteger(bytes) ||
				!Number.isSafeInteger(drops) ||
				bytes < 0 ||
				drops < 0
			)
				throw new Error("Invalid wire counters");
			return { time: row.time_ms, bytes, drops };
		});
	if (samples.length < 2) throw new Error("Missing wire samples");
	return samples.slice(1).map((sample, i) => {
		const before = samples[i];
		const elapsed = sample.time - before.time;
		if (elapsed <= 0 || sample.bytes < before.bytes || sample.drops < before.drops)
			throw new Error("Wire counters went backwards");
		return {
			from: before.time / 1000 - warmup,
			to: sample.time / 1000 - warmup,
			bps: (8000 * (sample.bytes - before.bytes)) / elapsed,
			drops: sample.drops - before.drops,
		};
	});
}
