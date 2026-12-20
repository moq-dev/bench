export async function copyI420(frame) {
	const { width, height } = frame.visibleRect;
	const data = new Uint8Array(4 + frame.allocationSize());
	new Uint16Array(data.buffer, 0, 2).set([width, height]);
	if (frame.format !== 'I420') throw Error('expected decoded I420, got ' + frame.format);
	await frame.copyTo(data.subarray(4));
	return data;
}
