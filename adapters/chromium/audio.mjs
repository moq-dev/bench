// Processor delivery can start with silence before the sender is connected.
// Keep the first post-origin block, then follow the 48 kHz sample clock.
// A whole missing block in the processor timeline starts a new segment.
export function recording(blocks, origin) {
	const kept = blocks.filter((b) => b.time >= origin);
	const pcm = new Int16Array(kept.reduce((n, b) => n + b.pcm.length, 0));
	const audio = [];
	let sample = 0;
	let anchor;
	for (const block of kept) {
		// Round to whole processor blocks so a little negative jitter at
		// the end of a gap doesn't hide a lost block.
		const elapsed = anchor && ((block.timestamp - anchor.timestamp) / 1000) * 48;
		if (!anchor || Math.round((elapsed - (sample - anchor.sample)) / block.pcm.length) > 0) {
			anchor = { timestamp: block.timestamp, sample };
			// Re-anchor on the processor clock. Callback delays can otherwise
			// make successive segments overlap.
			const capture_ms = kept[0].time + (block.timestamp - kept[0].timestamp) / 1000;
			audio.push({ sample, capture_ms });
		}
		pcm.set(block.pcm, sample);
		sample += block.pcm.length;
	}
	return { audio, pcm };
}
