// Turn processor blocks into contiguous PCM and the time each buffer played.
//
// No single block is trusted. Opening a device pulls several at once to fill
// it, and any read or device callback can run late.
export function recording(blocks, origin) {
	const pcm = new Int16Array(blocks.reduce((n, b) => n + b.pcm.length, 0));
	// Chromium stamps blocks queued before the stream reached its worker on
	// another clock, so a backward timestamp starts a new timeline. The promptest
	// read places each one.
	const offsets = [];
	for (const [i, { time, timestamp }] of blocks.entries()) {
		if (!i || timestamp < blocks[i - 1].timestamp) offsets.push(Infinity);
		offsets[offsets.length - 1] = Math.min(offsets.at(-1), time - timestamp / 1000);
	}
	// Express each block as the time sample zero would have had. That only moves
	// for good when a block is lost. A late block returns to it, so walk back from
	// the end and let the earliest later block bound every one before it.
	const runs = [];
	const late = [];
	let sample = pcm.length;
	let start = Infinity;
	for (let i = blocks.length - 1; i >= 0; --i) {
		const block = blocks[i];
		if (blocks[i + 1]?.timestamp < block.timestamp) offsets.pop();
		sample -= block.pcm.length;
		pcm.set(block.pcm, sample);
		const zero = offsets.at(-1) + block.timestamp / 1000 - sample / 48;
		// Round to whole blocks so jitter doesn't look like a lost one.
		if (Math.round(((start - zero) * 48) / block.pcm.length) > 0) runs.unshift({ end: sample + block.pcm.length });
		start = Math.min(start, zero);
		Object.assign(runs[0], { sample, start });
		late.push(block.time - start - sample / 48);
	}
	// The earliest block bounds the clock but the typical one keeps it.
	const typical = late.sort((a, b) => a - b)[(late.length - 1) >> 1];
	// Delivery can start with silence before the sender connects. Cut everything
	// from before the origin, wherever its reads landed.
	const audio = [];
	let cut;
	for (const run of runs) {
		const played = run.start + typical;
		const first = Math.max(run.sample, Math.round((origin - played) * 48));
		if (first >= run.end) continue;
		cut ??= first;
		audio.push({ sample: first - cut, capture_ms: played + first / 48 });
	}
	return { audio, pcm: pcm.slice(cut ?? pcm.length) };
}
