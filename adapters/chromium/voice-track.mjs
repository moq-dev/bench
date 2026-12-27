// Pace a live microphone or TTS track in 10 ms blocks: silence until a clip plays.
// A block is delivered once its last sample has sounded, so a clip's origin is
// 10 ms before its first block.
// Workers and the page each start performance.now() at their own origin.
const now = () => performance.timeOrigin + performance.now();
let clip;

async function send(writable) {
	const writer = writable.getWriter();
	const start = now();
	postMessage({ ready: true });
	for (let block = 0; ; ++block) {
		const due = start + block * 10;
		if (due > now()) await new Promise((resolve) => setTimeout(resolve, due - now()));
		if (clip && clip.origin === undefined) {
			clip.origin = due;
			clip.block = block + 1;
		}
		const at = clip ? (block - clip.block) * 480 : -480;
		// Pad the last chunk to the same 20 ms boundary as the other stacks.
		const live = at >= 0 && at < Math.ceil(clip.pcm.length / 960) * 960;
		const data = new Int16Array(480);
		if (live) data.set(clip.pcm.subarray(at, at + 480));
		const frame = new AudioData({
			format: 's16', sampleRate: 48000, numberOfChannels: 1, numberOfFrames: 480,
			timestamp: Math.round((due - 10) * 1000), data,
		});
		try {
			await writer.write(frame);
			// A 20 ms chunk enters the track in full on its second block. Report
			// acceptance only after the track has accepted that block.
			if (live && at % 960 === 480) {
				clip.handoffs.push(now());
				if (at === 480) postMessage({ started: { origin: clip.origin, handoff: clip.handoffs[0] } });
				if (at + 480 >= Math.ceil(clip.pcm.length / 960) * 960) postMessage({ handoffs: clip.handoffs });
			}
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
	if (data.pcm) clip = { pcm: data.pcm, handoffs: [] };
	const run = data.writable ? send(data.writable) : data.readable && receive(data.readable);
	run?.catch((error) => postMessage({ error: error.stack ?? String(error) }));
};
