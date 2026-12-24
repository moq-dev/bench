// Pace a live microphone or TTS track in 10 ms blocks: silence until a clip plays.
// A block is delivered once its last sample has sounded, so a clip's origin is
// 10 ms before its first block.
// Workers and the page each start performance.now() at their own origin.
const now = () => performance.timeOrigin + performance.now();
let clip;

async function send(writable) {
	const writer = writable.getWriter();
	const start = now();
	for (let block = 0; ; ++block) {
		const due = start + block * 10;
		if (due > now()) await new Promise((resolve) => setTimeout(resolve, due - now()));
		if (clip && clip.origin === undefined) {
			clip.origin = due;
			clip.block = block + 1;
			postMessage({ origin: due });
		}
		const data = new Int16Array(480);
		if (clip && block >= clip.block) data.set(clip.pcm.subarray((block - clip.block) * 480, (block - clip.block + 1) * 480));
		const frame = new AudioData({
			format: 's16', sampleRate: 48000, numberOfChannels: 1, numberOfFrames: 480,
			timestamp: Math.round((due - 10) * 1000), data,
		});
		try {
			await writer.write(frame);
		} finally {
			frame.close();
		}
	}
}

async function receive(readable) {
	const reader = readable.getReader();
	const blocks = [];
	for (;;) {
		const { value: frame, done } = await reader.read();
		if (done) break;
		try {
			if (frame.sampleRate !== 48000 || frame.numberOfChannels !== 1)
				throw Error('unexpected audio ' + frame.sampleRate + '/' + frame.numberOfChannels);
			const pcm = new Int16Array(frame.numberOfFrames);
			frame.copyTo(pcm, { planeIndex: 0, format: 's16' });
			blocks.push({ time: now(), timestamp: frame.timestamp, pcm });
			if (blocks.length === 1) postMessage({ first: true });
		} finally {
			frame.close();
		}
	}
	postMessage({ blocks });
}

self.onmessage = ({ data }) => {
	if (data.pcm) clip = { pcm: data.pcm };
	const run = data.writable ? send(data.writable) : data.readable && receive(data.readable);
	run?.catch((error) => postMessage({ error: error.stack ?? String(error) }));
};
