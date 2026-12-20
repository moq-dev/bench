import { recording } from './audio.mjs';
const now = () => performance.timeOrigin + performance.now();
const header = 'YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n';
const decoder = new TextDecoder();

async function transfer(path, body) {
	const response = await fetch(path, body ? { method: 'POST', body } : {});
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
	return origin;
}

async function receive({ video, audio }) {
	const picture = video.getReader();
	const sound = audio.getReader();
	const video_ms = [];
	const blocks = [];
	// Keep observing delivery while a loopback POST stalls. Bound copied
	// frames by the same two seconds as the processor and drain on stop.
	const pictures = new ReadableStream({
		async pull(controller) {
			const { value: frame, done } = await picture.read();
			if (done) return controller.close();
			const time = now();
			let data;
			try {
				const { width, height } = frame.visibleRect;
                const format = frame.format;
                if (format !== 'I420' && format !== 'NV12')
                    throw Error('expected decoded I420 or NV12, got ' + format);
                data = new Uint8Array(4 + frame.allocationSize({ format: 'I420' }));
				new Uint16Array(data.buffer, 0, 2).set([width, height]);
                await frame.copyTo(data.subarray(4), { format: 'I420' });
			} finally {
				frame.close();
			}
			// Distinguish frames delivered in one coarsened clock tick.
			video_ms.push(Math.max(time, (video_ms.at(-1) ?? 0) + 0.001));
			controller.enqueue(data);
		},
	}, { highWaterMark: 2 * 30 }).pipeTo(new WritableStream({
		// A typed-array POST makes DevTools copy each raw frame into its
		// network events. Blob keeps the same bytes off the debugger pipe.
		write: (data) => transfer('frame', new Blob([data])),
	}));
	async function samples() {
		for (;;) {
			const { value: frame, done } = await sound.read();
			if (done) return;
			try {
				if (frame.sampleRate !== 48000 || frame.numberOfChannels !== 1)
					throw Error('unexpected audio ' + frame.sampleRate + '/' + frame.numberOfChannels);
				const pcm = new Int16Array(frame.numberOfFrames);
				frame.copyTo(pcm, { planeIndex: 0, format: 's16' });
				blocks.push({ time: now(), timestamp: frame.timestamp, pcm });
			} finally {
				frame.close();
			}
		}
	}
	const stop = command('stop').then(async (origin) => {
		await Promise.all([picture.cancel(), sound.cancel()]);
		return origin;
	});
	const [, , origin] = await Promise.all([pictures, samples(), stop]);
    if (video_ms.some((time) => time < origin))
        throw Error('video frame arrived before playout origin');
    const { audio: log, pcm } = recording(blocks, origin);
	await transfer('pcm', pcm);
	return { video_ms, audio: log };
}

function command(name) {
	return new Promise((resolve) => {
		self.onmessage = ({ data }) => {
			if (name !== data.command) throw Error('expected ' + name);
			resolve(data.origin);
		};
		postMessage('ready');
	});
}

self.onmessage = ({ data }) => {
	const result = data.job === 'send' ? send(data) : receive(data);
	result
		.catch((error) => ({ error: error.stack ?? String(error) }))
		.then((value) => {
			postMessage(value);
			close();
		});
};
