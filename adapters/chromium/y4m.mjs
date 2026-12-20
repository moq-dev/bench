// Return native decoded geometry counts for the epoch-1 adapter manifest.
export function finish(sizes) {
	const histogram = {};
	for (const [width, height] of sizes) {
		const key = `${width}x${height}`;
		histogram[key] = (histogram[key] ?? 0) + 1;
	}
	return histogram;
}
