import * as Publish from "@moq/publish";
import * as Watch from "@moq/watch";

const wall = () => performance.timeOrigin + performance.now();
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const width = 1280,
	height = 720;
const name = Publish.Net.Path.from("bench.hang");

// Observe actual WebCodecs calls, excluding capability probes that only configure a codec.
function backend(type, method) {
	const original = type.prototype[method];
	let observed;
	type.prototype[method] = function (...args) {
		const result = original.apply(this, args);
		observed = this.constructor.name;
		return result;
	};
	return () => {
		if (!observed) throw Error("no " + method + " calls");
		return observed;
	};
}

window.setup = async ({ role, expected, pin }) => {
	const connection = new Publish.Net.Connection({
		url: new URL("https://" + expected + "/"),
		websocket: { enabled: false },
		webtransport: { serverCertificateHashes: [{ value: pin }] },
	});
	await new Promise((resolve, reject) => {
		connection.failure.subscribe((error) => {
			if (error) reject(error);
		});
		connection.error.subscribe((error) => {
			if (error) reject(error);
		});
		connection.status.subscribe((status) => {
			if (status === "connected") resolve();
		});
	});
	window.disconnect = () => connection.close();
	if (role === "sender") publish(connection);
	else watch(connection);
};

function publish(connection) {
	const estimates = [];
	connection.sample.subscribe((sample) => {
		if (sample?.estimatedSendRate !== undefined) estimates.push(sample.estimatedSendRate);
	});
	const encoder = backend(VideoEncoder, "encode");
	let video, audio;
	const frames = new ReadableStream({
		start(c) {
			video = c;
		},
	});
	const samples = new ReadableStream({
		start(c) {
			audio = c;
		},
	});
	const capture = new Publish.Video.Capture({ source: { frames, frameRate: 30 } });
	const sound = new Publish.Audio.Capture({ source: { samples, sampleRate: 48000, channelCount: 1 } });
	const broadcast = new Publish.Broadcast({
		origin: connection.origin,
		name,
		enabled: true,
		onDemand: "all",
		display: capture.out.display,
		probe: connection.probe,
		sample: connection.sample,
	});
	const options = { broadcast, bandwidth: connection.allocator, enabled: true };
	const layers = [
		...[1, 0.25, 0.0625].map(
			(scale) =>
				new Publish.Video.Encoder("video/" + 720 * Math.sqrt(scale), {
					...options,
					capture,
					config: { codec: "avc1.4D401F", maxScale: scale },
				}),
		),
		new Publish.Audio.Encoder("audio", {
			...options,
			capture: sound,
			config: { codec: { mime: "opus", bitrate: 64000 } },
		}),
	];
	for (const layer of layers)
		layer.out.error.subscribe((error) => {
			if (error) throw error;
		});

	window.play = async ({ samples: length, header }) => {
		const pcm = await new OfflineAudioContext(1, length, 48000).decodeAudioData(
			await (await fetch("/audio")).arrayBuffer(),
		);
		if (pcm.length !== length) throw Error("incorrect audio length");
		const reader = (await fetch("/video")).body.getReader({ mode: "byob" });
		async function read(size) {
			const { value } = await reader.read(new Uint8Array(size), { min: size });
			if (value?.length !== size) throw Error("truncated Y4M");
			return value;
		}
		await read(header);
		const size = (width * height * 3) / 2 + 6;
		let next = await read(size);
		const origin = wall();
		const pts = Publish.MediaClock.now().asMicros();
		async function pictures() {
			for (let i = 0; i < length / 1600; i++) {
				const bytes = await next;
				if (new TextDecoder().decode(bytes.subarray(0, 6)) !== "FRAME\n") throw Error("invalid frame");
				const ms = (i * 1000) / 30;
				await wait(origin + ms - wall());
				video.enqueue(
					new VideoFrame(bytes.subarray(6), {
						format: "I420",
						codedWidth: width,
						codedHeight: height,
						timestamp: pts + Math.round(ms * 1000),
					}),
				);
				if (i + 1 < length / 1600) next = read(size);
			}
			if (!(await reader.read(new Uint8Array(1))).done) throw Error("extra frames");
		}
		async function soundBlocks() {
			for (let i = 0; i < length; i += 960) {
				await wait(origin + i / 48 - wall());
				audio.enqueue(
					new AudioData({
						format: "f32-planar",
						sampleRate: 48000,
						numberOfChannels: 1,
						numberOfFrames: 960,
						timestamp: pts + (i / 48) * 1000,
						data: pcm.getChannelData(0).subarray(i, i + 960),
					}),
				);
			}
		}
		await Promise.all([pictures(), soundBlocks()]);
		await wait(origin + length / 48 - wall());
		audio.close();
		video.close();
		return origin;
	};
	window.report = () => ({
		encoder: encoder(),
		estimates,
		transport: connection.transport.peek(),
		layers: layers.map((layer) => ({ ...layer.out.stats.peek(), catalog: layer.out.catalog.peek() })),
	});
}

function watch(connection) {
	const decoder = backend(VideoDecoder, "decode");
	const canvas = document.createElement("canvas");
	canvas.style.cssText = "width:1280px;height:720px";
	document.body.append(canvas);
	const player = new Watch.Player({
		origin: connection.origin,
		name,
		video: { canvas, visible: "always", backend: "2d" },
		audio: { volume: 1 },
		viewer: { viewers: connection.viewers },
	});
	for (const item of [player.video, player.audio, player.renderer]) {
		item.out.error.subscribe((error) => {
			if (error) throw error;
		});
	}
	const video_ms = [],
		audio = [],
		buffers = [],
		missing = [],
		rendered = {};
	const output = new OffscreenCanvas(width, height).getContext("2d", { willReadFrequently: true });
	let writes = Promise.resolve();
	let drawMs = 0;
	const stop = player.renderer.painted.subscribe((frame) => {
		if (!frame) return;
		video_ms.push(wall());
		rendered[frame.displayHeight] = (rendered[frame.displayHeight] ?? 0) + 1;
		output.drawImage(canvas, 0, 0, width, height);
		const body = output.getImageData(0, 0, width, height).data;
		drawMs += wall() - video_ms.at(-1);
		// Blobs stay out of DevTools request-body serialization on the render thread.
		writes = writes.then(() => post("/paint", new Blob([body])));
	});
	let tap;
	player.audio.out.root.subscribe(async (root) => {
		if (!root) return;
		if (tap) throw Error("changed audio graph");
		const ctx = root.context;
		await ctx.audioWorklet.addModule(
			URL.createObjectURL(
				new Blob(
					[
						`
            // The player's render worklet reports what its ring owed and did not supply each
            // quantum, before this downstream tap renders it. Time stretching never counts.
            let missing = 0;
            globalThis[Symbol.for("@moq/watch/rendered")] = (_frame, samples) => { missing = samples; };
            registerProcessor("tap", class extends AudioWorkletProcessor {
                process(inputs) {
                    const samples = inputs[0][0] ?? new Float32Array(128);
                    this.port.postMessage({time: currentTime, samples, missing});
                    missing = 0;
                    return true;
                }
            });`,
					],
					{ type: "text/javascript" },
				),
			),
		);
		tap = new AudioWorkletNode(ctx, "tap", { numberOfOutputs: 0 });
		tap.port.onmessage = ({ data }) => {
			if (!audio.length) {
				const stamp = ctx.getOutputTimestamp();
				if (!stamp.performanceTime) return;
				window.recording = true;
				audio.push({
					sample: 0,
					capture_ms:
						performance.timeOrigin + stamp.performanceTime + (data.time - stamp.contextTime) * 1000,
				});
			}
			buffers.push(
				Int16Array.from(data.samples, (x) => Math.min(32767, Math.max(-32768, Math.round(x * 32768)))),
			);
			missing.push(data.missing);
		};
		root.connect(tap);
	});
	const codecs = {};
	for (const kind of ["video", "audio"]) {
		player[kind].source.out.config.subscribe((config) => {
			if (!config) return;
			const codec = config.codec;
			if (kind === "video" && /^avc[13]\./i.test(codec)) codecs.video_codec = "h264";
			else if (kind === "audio" && codec === "opus") codecs.audio_codec = codec;
			else throw Error("unexpected codec " + codec);
		});
	}
	window.finish = async (origin) => {
		await wait(player.sync.out.maxDelay.peek().asMillis() + player.in.stretch.peek().asMillis());
		stop();
		tap.port.close();
		// The tap starts before the source. Exclude only setup before the scheduled origin.
		const rate = tap.context.sampleRate;
		const setup = Math.max(0, Math.ceil(((origin - audio[0].capture_ms) * rate) / 1000));
		audio[0].capture_ms += (setup * 1000) / rate;
		await Promise.all([writes, post("/pcm", new Blob(buffers).slice(setup * 2))]);
		const stats = player.audio.out.stats.peek();
		const playout = stats && {
			skips: stats.skips,
			underruns: stats.underruns,
			accelerated_ms: stats.accelerated.asMillis(),
			trimmed_ms: stats.trimmed.asMillis(),
			gaps: gaps(missing, buffers, setup, rate),
		};
		return {
			video_ms,
			audio,
			playout,
			sample_rate: rate,
			decoder: decoder(),
			transport: connection.transport.peek(),
			...codecs,
			rendered,
			drawMs,
			received: player.video.out.stats.peek()?.frames,
		};
	};
}

// Fold the render worklet's per-quantum shortfall into runs of missing samples after the origin,
// ignoring the tune-in before the ring first supplies audio.
function gaps(missing, buffers, setup, rate) {
	const runs = [];
	let at = -setup,
		started = false,
		open;
	missing.forEach((samples, i) => {
		const length = buffers[i].length;
		if (!started && samples < length) started = true;
		if (!started || !samples) open = undefined;
		else if (at >= 0) {
			if (!open) runs.push((open = { at_ms: ((at + length - samples) * 1000) / rate, ms: 0 }));
			open.ms += (samples * 1000) / rate;
		}
		at += length;
	});
	return runs;
}

async function post(url, body) {
	const response = await fetch(url, { method: "POST", body });
	if (!response.ok) throw Error("capture failed");
}
