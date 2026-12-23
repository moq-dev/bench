// The media page: @moq/publish in the sending role and @moq/watch in the receiving one.
import * as Publish from "@moq/publish";
import * as Watch from "@moq/watch";

const WIDTH = 1280;
const HEIGHT = 720;
const HEADER = "YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n";
/** Opus and the stamped WAV both run at 48 kHz, in 20 ms packets. */
const RATE = 48000;
const PACKET = 960;
const name = Publish.Net.Path.from("bench.hang");
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
const text = (bytes) => new TextDecoder().decode(bytes);

// A signal swallows what its subscribers throw. Reject outside it so the driver sees a page error.
const failed = (signal) => signal.subscribe((error) => error && void Promise.reject(error));

function until(signal, accept) {
	return new Promise((resolve) => {
		const check = (value) => accept(value) && resolve(value);
		signal.subscribe(check);
		check(signal.peek());
	});
}

// Name the WebCodecs API that really ran, not a capability probe that only configured it.
function observe(type, method) {
	const original = type.prototype[method];
	let observed;
	type.prototype[method] = function (...args) {
		observed = this.constructor.name;
		return original.apply(this, args);
	};
	return () => {
		if (!observed) throw Error(`no ${method} calls`);
		return `WebCodecs ${observed}`;
	};
}

// Count what MoQ hands to QUIC on its group streams. Its encoders also produce groups that MoQ
// itself drops while the link is behind, which never reach the transport.
let offered = 0;
let accepted = 0;
const open = WebTransport.prototype.createUnidirectionalStream;
WebTransport.prototype.createUnidirectionalStream = async function (...args) {
	const stream = await open.apply(this, args);
	const getWriter = stream.getWriter;
	stream.getWriter = () => {
		const writer = getWriter.call(stream);
		const write = writer.write;
		writer.write = (chunk) => {
			offered += chunk.byteLength;
			const done = write.call(writer, chunk);
			done.then(() => (accepted += chunk.byteLength), () => {});
			return done;
		};
		return writer;
	};
	return stream;
};

let connection;
let sessions = 0;
window.connect = async ({ endpoint, pin }) => {
	connection = new Publish.Net.Connection({
		url: new URL(`https://${endpoint}/`),
		websocket: { enabled: false },
		webtransport: { serverCertificateHashes: [{ algorithm: "sha-256", value: Uint8Array.fromHex(pin) }] },
	});
	failed(connection.error);
	connection.status.subscribe((status) => {
		if (status === "connected") sessions++;
	});
	await until(connection.status, (status) => status === "connected");
};
const session = () => ({ transport: connection.transport.peek(), sessions });

window.publish = () => {
	const encoder = observe(VideoEncoder, "encode");
	const estimates = [];
	connection.sample.subscribe((sample) => {
		if (sample?.estimatedSendRate !== undefined) estimates.push(sample.estimatedSendRate);
	});
	let video;
	let audio;
	const frames = new ReadableStream({ start: (controller) => (video = controller) });
	const samples = new ReadableStream({ start: (controller) => (audio = controller) });
	const capture = new Publish.Video.Capture({ source: { frames, frameRate: 30 } });
	const sound = new Publish.Audio.Capture({ source: { samples, sampleRate: RATE, channelCount: 1 } });
	const broadcast = new Publish.Broadcast({
		origin: connection.origin,
		name,
		onDemand: "all",
		display: capture.out.display,
		probe: connection.probe,
		sample: connection.sample,
	});
	const options = { broadcast, bandwidth: connection.allocator };
	const ladder = [0.0625, 0.25, 1].map(
		(scale) =>
			new Publish.Video.Encoder(`video/${HEIGHT * Math.sqrt(scale)}`, {
				...options,
				capture,
				config: { codec: "avc1.4D401F", maxScale: scale },
			}),
	);
	const speech = new Publish.Audio.Encoder("audio", {
		...options,
		capture: sound,
		config: { codec: { mime: "opus", bitrate: 64000 } },
	});
	for (const layer of [...ladder, speech]) failed(layer.out.error);

	window.play = async () => {
		const wav = await (await fetch("/audio")).arrayBuffer();
		const pcm = (await new OfflineAudioContext(1, 1, RATE).decodeAudioData(wav)).getChannelData(0);
		const count = pcm.length / (RATE / 30);
		const reader = (await fetch("/video")).body.getReader({ mode: "byob" });
		async function read(size) {
			const { value } = await reader.read(new Uint8Array(size), { min: size });
			if (value?.length !== size) throw Error("truncated Y4M");
			return value;
		}
		async function picture() {
			const bytes = await read(6 + WIDTH * HEIGHT * 1.5);
			if (text(bytes.subarray(0, 6)) !== "FRAME\n") throw Error("invalid Y4M frame");
			return bytes.subarray(6);
		}
		if (text(await read(HEADER.length)) !== HEADER) throw Error("expected stamped 720p30 Y4M");
		let next = await picture();
		const origin = performance.now();
		const pts = Publish.MediaClock.now().asMicros();
		window.started(origin);
		async function pictures() {
			for (let i = 0; i < count; i++) {
				const pixels = await next;
				const ms = (i * 1000) / 30;
				await wait(origin + ms - performance.now());
				video.enqueue(
					new VideoFrame(pixels, {
						format: "I420",
						codedWidth: WIDTH,
						codedHeight: HEIGHT,
						timestamp: pts + Math.round(ms * 1000),
					}),
				);
				if (i + 1 < count) next = picture();
			}
			if (!(await reader.read(new Uint8Array(1))).done) throw Error("extra Y4M frames");
		}
		async function packets() {
			for (let i = 0; i < pcm.length; i += PACKET) {
				await wait(origin + i / 48 - performance.now());
				audio.enqueue(
					new AudioData({
						format: "f32-planar",
						sampleRate: RATE,
						numberOfChannels: 1,
						numberOfFrames: PACKET,
						timestamp: pts + (i / 48) * 1000,
						data: pcm.subarray(i, i + PACKET),
					}),
				);
			}
		}
		await Promise.all([pictures(), packets()]);
		await wait(origin + pcm.length / 48 - performance.now());
		audio.close();
		video.close();
		return pcm.length / 48;
	};
	window.published = () => ({
		...session(),
		encoder: encoder(),
		estimates,
		offered: { offered, accepted },
		layers: ladder.map(({ name, out }) => ({ name, ...out.stats.peek(), catalog: out.catalog.peek() })),
		audio: { ...speech.out.stats.peek(), catalog: speech.out.catalog.peek() },
	});
};

const TAP = `
	// The player's render worklet reports what its ring owed and did not supply each quantum,
	// before this downstream tap renders it. Time stretching never counts.
	let missing = 0;
	globalThis[Symbol.for("@moq/watch/rendered")] = (_frame, samples) => { missing = samples; };
	registerProcessor("tap", class extends AudioWorkletProcessor {
		process(inputs) {
			this.port.postMessage({ time: currentTime, samples: inputs[0][0]?.slice() ?? new Float32Array(128), missing });
			missing = 0;
			return true;
		}
	});`;

window.watch = async () => {
	const decoder = observe(VideoDecoder, "decode");
	const canvas = document.createElement("canvas");
	canvas.style.cssText = `width:${WIDTH}px;height:${HEIGHT}px`;
	document.body.append(canvas);
	const player = new Watch.Player({
		origin: connection.origin,
		name,
		video: { canvas, visible: "always", backend: "2d" },
		audio: { volume: 1 },
		viewer: { viewers: connection.viewers },
	});
	for (const { out } of [player.video, player.audio, player.renderer]) failed(out.error);

	const video = [];
	const output = new OffscreenCanvas(WIDTH, HEIGHT).getContext("2d", { willReadFrequently: true });
	let uploads = Promise.resolve();
	const stop = player.renderer.painted.subscribe((frame) => {
		if (!frame) return;
		const { width, height } = frame.visibleRect;
		video.push({ at: performance.now(), width, height });
		output.drawImage(canvas, 0, 0, WIDTH, HEIGHT);
		// Blobs stay out of DevTools request-body serialization on the render thread.
		const pixels = new Blob([output.getImageData(0, 0, WIDTH, HEIGHT).data]);
		uploads = uploads.then(() => post("/paint", pixels));
	});

	const root = await until(player.audio.out.root, Boolean);
	const { context } = root;
	await context.audioWorklet.addModule(URL.createObjectURL(new Blob([TAP], { type: "text/javascript" })));
	const tap = new AudioWorkletNode(context, "tap", { numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
	const recording = Promise.withResolvers();
	const blocks = [];
	const marks = [];
	const gaps = [];
	let samples = 0;
	let supplied = false;
	let gap;
	// When the context's time zero is heard, on the page's clock.
	let zero;
	let moved;
	tap.port.onmessage = ({ data }) => {
		const stamp = context.getOutputTimestamp();
		if (stamp.performanceTime) {
			const reading = stamp.performanceTime - stamp.contextTime * 1000;
			if (Math.abs(reading - zero) <= 50) moved = undefined;
			// The player suspends its context while nothing plays, which stops the context's clock.
			// A context that just resumed can pair two unrelated times once, so a second stamp must agree.
			else if (!moved || Math.abs(reading - moved.zero) > 50)
				moved = { zero: reading, stamp: stamp.performanceTime, time: data.time, sample: samples };
			else if (stamp.performanceTime !== moved.stamp) {
				const from = zero === undefined ? { time: data.time, sample: 0 } : moved;
				zero = moved.zero;
				marks.push({ sample: from.sample, at: zero + from.time * 1000 });
				moved = undefined;
				recording.resolve();
			}
		}
		if (zero === undefined) return;
		// Fold the shortfall into runs, after the ring first supplies audio.
		supplied ||= data.missing < data.samples.length;
		if (!supplied || !data.missing) gap = undefined;
		else {
			if (!gap) gaps.push((gap = { at: zero + data.time * 1000, ms: 0 }));
			gap.ms += (data.missing * 1000) / context.sampleRate;
		}
		samples += data.samples.length;
		blocks.push(Int16Array.from(data.samples, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32768)))));
	};
	root.connect(tap);
	await recording.promise;

	window.watched = async () => {
		const { sync } = player;
		await wait(sync.out.maxDelay.peek().asMillis() + player.in.stretch.peek().asMillis());
		stop();
		tap.port.close();
		await Promise.all([uploads, post("/pcm", new Blob(blocks))]);
		const stats = player.audio.out.stats.peek();
		const catalog = player.broadcast.out.catalog.peek();
		return {
			...session(),
			decoder: decoder(),
			video,
			marks,
			gaps,
			sample_rate: context.sampleRate,
			renditions: Object.entries(catalog.video.renditions).map(([name, config]) => ({
				name,
				codec: config.codec,
				width: config.codedWidth,
				height: config.codedHeight,
			})),
			playing: { video: player.video.source.out.config.peek().codec, audio: player.audio.source.out.config.peek().codec },
			received: player.video.out.stats.peek()?.frames,
			playout: {
				delay_ms: sync.out.delay.peek().asMillis(),
				skips: stats.skips,
				underruns: stats.underruns,
				stalls: stats.stalls,
				late: stats.late,
				accelerated_ms: stats.accelerated.asMillis(),
				trimmed_ms: stats.trimmed.asMillis(),
			},
		};
	};
};

async function post(url, body) {
	const response = await fetch(url, { method: "POST", body });
	if (!response.ok) throw Error("capture failed");
}
