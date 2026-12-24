// Reads one seed's voice-timeline.jsonl. Times are in seconds from the start of the caller's sentence.

const TICK_S = 0.01;

/** 10 ms of the caller's sentence, and how late it arrived in milliseconds, or null if it never did. */
export interface Tick {
	at: number;
	delay: number | null;
}

/** Parse the caller's sentence, refusing rows without the fields this chart draws. A test of echo logs on past its end. */
export function parse(text: string, seconds: number | null): Tick[] {
	const rows = text
		.trim()
		.split("\n")
		.filter(Boolean)
		.map((line, i) => {
			const row = JSON.parse(line);
			if (row.sample_10ms !== i || !(row.latency_ms === null || typeof row.latency_ms === "number"))
				throw new Error(`timeline row ${i} has an unknown shape`);
			return { at: i * TICK_S, delay: row.latency_ms };
		});
	if (seconds === null) return rows;
	const length = Math.round(seconds / TICK_S);
	if (rows.length < length) throw new Error(`the timeline stops after ${rows.length} of ${length} rows`);
	return rows.slice(0, length);
}

/** Join neighbors that did or did not arrive. */
export function spans(ticks: Tick[], lost: boolean): { from: number; to: number }[] {
	const found: { from: number; to: number }[] = [];
	for (const { at, delay } of ticks) {
		if ((delay === null) !== lost) continue;
		const last = found.at(-1);
		if (last && at - last.to < TICK_S / 2) last.to = at + TICK_S;
		else found.push({ from: at, to: at + TICK_S });
	}
	return found;
}

/** Sum up each stretch of the sentence for a table. */
export function parts(ticks: Tick[], every = 0.5) {
	const found: { at: number; arrived: number; low: number | null; high: number | null }[] = [];
	const size = Math.round(every / TICK_S);
	for (let i = 0; i < ticks.length; i += size) {
		const slice = ticks.slice(i, i + size);
		const delays = slice.flatMap(({ delay }) => (delay === null ? [] : [delay]));
		found.push({
			at: slice[0].at,
			arrived: delays.length / slice.length,
			low: delays.length ? Math.min(...delays) : null,
			high: delays.length ? Math.max(...delays) : null,
		});
	}
	return found;
}
