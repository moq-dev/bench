// Reads one seed's voice-timeline.jsonl or reply-timeline.jsonl. Times are in seconds from the start of the turn.

const TICK_S = 0.01;
/** How much of the reply each hand-off in adapter.json carries. */
const CHUNK_S = 0.02;

/** A stretch of a turn that the test did something to. Without an end, it lasts as long as the turn. */
export interface Band {
	from: number;
	to: number | null;
	label: string;
}

/** 10 ms of a turn, and how late it arrived in milliseconds, or null if it never did. */
export interface Tick {
	at: number;
	delay: number | null;
}

/** Parse a turn, refusing rows without the fields this chart draws. A test of echo logs on past its end. */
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

/**
 * Move bands from the clock to the reply's own time, using when the agent handed over each chunk.
 * Most agents make the reply faster than it plays, so half a second of outage can hit seconds of speech.
 */
export function made(bands: Band[], handoffs: number[], ticks: Tick[]): Band[] {
	if (handoffs.length !== Math.ceil((ticks.length * TICK_S) / CHUNK_S - 1e-9))
		throw new Error(`${handoffs.length} hand-offs do not match ${ticks.length} timeline rows`);
	const chunk = (at: number) => {
		const found = handoffs.findIndex((handoff) => handoff - handoffs[0] >= 1000 * at);
		return found < 0 ? null : found * CHUNK_S;
	};
	return bands.flatMap(({ from, to, label }) => {
		const start = chunk(from);
		return start === null ? [] : [{ from: start, to: to === null ? null : chunk(to), label }];
	});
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

/** Sum up each stretch of the turn for a table. */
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
