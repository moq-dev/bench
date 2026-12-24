const median = (values) => values.toSorted((a, b) => a - b)[(values.length - 1) >> 1];

// Turn processor blocks into contiguous PCM and the time each buffer played.
//
// No single block is trusted. Opening a device pulls several at once to fill
// it, and any read or device callback can run late. Samples count at the
// track's own rate.
export function recording(blocks, origin, rate = 48000) {
	const perMs = rate / 1000;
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
	const zeros = [];
	let sample = pcm.length;
	let bound = Infinity;
	for (let i = blocks.length - 1; i >= 0; --i) {
		const block = blocks[i];
		if (blocks[i + 1]?.timestamp < block.timestamp) offsets.pop();
		sample -= block.pcm.length;
		pcm.set(block.pcm, sample);
		bound = Math.min(bound, offsets.at(-1) + block.timestamp / 1000 - sample / perMs);
		zeros[i] = bound;
	}
	// These bounds never fall. Round their rise since the run began to whole
	// blocks, so jitter doesn't look like a lost one.
	const runs = [];
	for (const [i, { time, pcm }] of blocks.entries()) {
		if (!i || Math.round(((zeros[i] - runs.at(-1).zeros[0]) * perMs) / pcm.length) > 0)
			runs.push({ sample, zeros: [], reads: [] });
		const run = runs.at(-1);
		run.zeros.push(zeros[i]);
		run.reads.push(time - sample / perMs);
		run.end = sample += pcm.length;
	}
	// Late blocks can lead into a loss, so a run's middle block places it. The
	// earliest block bounds that clock but the typical one keeps it.
	for (const run of runs) run.start = median(run.zeros);
	const typical = median(runs.flatMap(({ reads, start }) => reads.map((read) => read - start)));
	// Delivery can start with silence before the sender connects. Cut everything
	// from before the origin, wherever its reads landed.
	const audio = [];
	let cut;
	for (const run of runs) {
		const played = run.start + typical;
		// Allow for float error on a block that plays exactly at the origin.
		const first = Math.max(run.sample, Math.ceil((origin - played) * perMs - 1e-6));
		if (first >= run.end) continue;
		cut ??= first;
		audio.push({ sample: first - cut, capture_ms: played + first / perMs });
	}
	return { audio, pcm: pcm.slice(cut ?? pcm.length) };
}
