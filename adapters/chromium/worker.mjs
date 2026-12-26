import { recording } from './audio.mjs';
import { frameId } from './media.mjs';
const now = () => performance.timeOrigin + performance.now();
const header = 'YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n';
const decoder = new TextDecoder();

async function transfer(path, body) {
	// Caching the clip on disk as it plays delays the media sent beside it.
	const response = await fetch(path, body ? { method: 'POST', body } : { cache: 'no-store' });
	if (!response.ok) throw Error(path + ': ' + response.status);
	return response;
}

async function write(writer, frame) {
	try {
		await writer.write(frame);
	} finally {
		frame.close();
	}
}

async function send({ video, audio }) {
	const pcm = new Int16Array(await (await transfer('pcm')).arrayBuffer());
	if (!pcm.length || pcm.length % 48000) throw Error('expected whole seconds of stamped PCM');
	const reader = (await transfer('video')).body.getReader({ mode: 'byob' });
	async function read(size) {
		const { value } = await reader.read(new Uint8Array(size), { min: size });
		if (value?.length !== size) throw Error('short Y4M');
		return value;
	}
	async function nextFrame() {
		const bytes = await read(6 + 1280 * 720 * 1.5);
		if (decoder.decode(bytes.subarray(0, 6)) !== 'FRAME\n') throw Error('bad Y4M frame');
		return bytes.subarray(6);
	}
	if (decoder.decode(await read(header.length)) !== header) throw Error('bad Y4M header');
	let pixels = await nextFrame();
	const picture = video.getWriter();
	const sound = audio.getWriter();
	await command('play');
	const origin = now();
	postMessage({ origin });
	async function pace(ms) {
		const delay = origin + ms - now();
		if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
		return Math.round((origin - performance.timeOrigin + ms) * 1000);
	}
	async function pictures() {
		for (let i = 0; i < pcm.length / 1600; ++i) {
			if (i) pixels = await nextFrame();
			await write(
				picture,
				new VideoFrame(pixels, {
					format: 'I420',
					codedWidth: 1280,
					codedHeight: 720,
					timestamp: await pace((i * 1000) / 30),
				}),
			);
		}
		if (!(await reader.read(new Uint8Array(1))).done) throw Error('extra Y4M data');
	}
	async function samples() {
		// libwebrtc consumes 10 ms blocks.
		for (let i = 0; i < pcm.length; i += 480) {
			await write(
				sound,
				new AudioData({
					format: 's16',
					sampleRate: 48000,
					numberOfChannels: 1,
					numberOfFrames: 480,
					timestamp: await pace(i / 48),
					data: pcm.subarray(i, i + 480),
				}),
			);
		}
	}
	await Promise.all([pictures(), samples()]);
	return {};
}

async function pixels(frame) {
	const { width, height } = frame.visibleRect;
	try {
		const data = new Uint8Array(4 + frame.allocationSize());
		new Uint16Array(data.buffer, 0, 2).set([width, height]);
		if (frame.format !== 'I420') throw Error('expected decoded I420, got ' + frame.format);
		await frame.copyTo(data.subarray(4));
		return data;
	} finally {
		frame.close();
	}
}

// A typed-array POST makes DevTools copy each raw frame into its network events.
const upload = (data) => transfer('frame', new Blob([data]));

// Canvas paints are pushed synchronously. Drain every transferred frame in paint order.
async function canvas() {
	let count = 0;
	let queue;
	const frames = new ReadableStream({
		start(controller) { queue = controller; },
	}, { highWaterMark: 2 * 30 });
	const stop = command('stop', ({ frame }) => {
		// The same two seconds of backlog as the track processor. Never drop a paint.
		if (queue.desiredSize <= 0) throw Error('canvas capture fell behind');
		queue.enqueue(frame);
	}).then(() => queue.close());
	const drain = frames.pipeTo(new WritableStream({
		async write(frame) {
			await upload(await pixels(frame));
			count++;
		},
	}));
	await Promise.all([stop, drain]);
	return { count };
}

async function receive() {
	// Tracks can start long before their streams arrive, so read each at once.
	const streams = { video: Promise.withResolvers(), audio: Promise.withResolvers() };
	const picture = streams.video.promise.then((stream) => stream.getReader());
	const sound = streams.audio.promise.then((stream) => stream.getReader());
	const decoded = [];
	const blocks = [];
	let rate;
	// Keep observing delivery while a loopback POST stalls. Bound copied
	// frames by the same two seconds as the processor and drain on stop.
	const pictures = new ReadableStream({
		async pull(controller) {
			const { value: frame, done } = await (await picture).read();
			if (done) return controller.close();
			const time = now();
			const id = frameId(frame.metadata().rtpTimestamp, frame.timestamp);
			const { width, height } = frame.visibleRect;
			const data = await pixels(frame);
			decoded.push({ time, id, width, height });
			controller.enqueue(data);
		},
	}, { highWaterMark: 2 * 30 }).pipeTo(new WritableStream({
		write: upload,
	}));
	async function samples() {
		const reader = await sound;
		for (;;) {
			const { value: frame, done } = await reader.read();
			if (done) return;
			try {
				if (frame.sampleRate !== rate || frame.numberOfChannels !== 1)
					throw Error('unexpected audio ' + frame.sampleRate + '/' + frame.numberOfChannels);
				const pcm = new Int16Array(frame.numberOfFrames);
				frame.copyTo(pcm, { planeIndex: 0, format: 's16' });
				blocks.push({ time: now(), timestamp: frame.timestamp, pcm });
			} finally {
				frame.close();
			}
		}
	}
	const stop = command('stop', ({ kind, stream, sampleRate }) => {
		if (kind === 'audio') rate = sampleRate;
		streams[kind].resolve(stream);
	}).then(async (origin) => {
		await Promise.all([picture, sound].map(async (reader) => (await reader).cancel()));
		return origin;
	});
	const [, , origin] = await Promise.all([pictures, samples(), stop]);
	const { audio: log, pcm } = recording(blocks, origin, rate);
	await transfer('pcm', pcm);
	return { video: decoded, audio: log };
}

// Wait for one command, handing over any streams attached before it.
function command(name, attach) {
	return new Promise((resolve) => {
		self.onmessage = ({ data }) => {
			if (attach && data.command === 'attach') return attach(data);
			if (name !== data.command) throw Error('expected ' + name);
			resolve(data.origin);
		};
		postMessage('ready');
	});
}

self.onmessage = ({ data }) => {
	const result = { send, receive, canvas }[data.job](data);
	result
		.catch((error) => ({ error: error.stack ?? String(error) }))
		.then((value) => {
			postMessage(value);
			close();
		});
};
