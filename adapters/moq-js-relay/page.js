// The media page: @moq/publish in the sending role and @moq/watch in the receiving one.
import * as Publish from "@moq/publish";
import * as Watch from "@moq/watch";

const name = Publish.Net.Path.from("bench.hang");
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// Epoch 1's deepest queue holds 2 s, but a rate step can stretch it. The LiveKit row waits as long.
const TAIL_MS = 10000;
// The halving ladder of the SFU rows, as shares of the pixels. Without a relay, only its top encodes.
const LADDER = { low: 0.0625, mid: 0.25, high: 1 };

// A signal swallows what its subscribers throw. Reject outside it so the driver sees a page error.
const failed = (signal) => signal.subscribe((error) => error && void Promise.reject(error));

function until(signal, accept) {
	return new Promise((resolve) => {
		const check = (value) => accept(value) && resolve(value);
		signal.subscribe(check);
		check(signal.peek());
	});
}

// Check the native WebCodecs constructors. Runtime stats and captured playout below establish
// which codecs actually processed media.
function webcodecs(type, name, method) {
	if (typeof type !== "function" || typeof type.prototype?.[method] !== "function")
		throw Error(`missing native ${name}`);
	return `WebCodecs ${type.name || name}`;
}

let connection;
let sessions = 0;
let media;
let offset;
window.connect = async ({ endpoint, pin }) => {
	media = await import(new URL("media.mjs", location.href).href);
	offset = await media.monotonic();
	connection = new Publish.Net.Connection({
		url: new URL(`https://${endpoint}/`),
		websocket: false,
		webtransport: { serverCertificateHashes: [{ algorithm: "sha-256", value: Uint8Array.fromHex(pin) }] },
	});
	failed(connection.error);
	connection.status.subscribe((status) => {
		if (status === "connected") sessions++;
	});
	await until(connection.status, (status) => status === "connected");
};
const session = () => ({ transport: connection.transport.peek(), sessions });

window.publish = async (ladder) => {
	const encoder = webcodecs(VideoEncoder, "VideoEncoder", "encode");
	const input = await media.source();
	const [picture] = input.stream.getVideoTracks();
	const [sound] = input.stream.getAudioTracks();
	const capture = new Publish.Video.Capture({ source: picture });
	const broadcast = new Publish.Broadcast({
		origin: connection.origin,
		name,
		onDemand: "all",
		display: capture.out.display,
		stats: true,
		probe: connection.probe,
		sample: connection.sample,
	});
	const options = { broadcast, bandwidth: connection.allocator };
	const layers = Object.entries(ladder ? LADDER : { high: LADDER.high }).map(
		([rung, maxScale]) =>
			new Publish.Video.Encoder(`video/${rung}`, {
				...options,
				capture,
				config: { codec: "avc1.4D401F", maxScale },
			}),
	);
	layers.push(
		new Publish.Audio.Encoder("audio", {
			...options,
			// The clip is mono, but the track does not say so as a microphone's would.
			capture: new Publish.Audio.Capture({ source: sound, channelCount: 1 }),
			config: { codec: "opus" },
		}),
	);
	for (const layer of layers) failed(layer.out.error);

	// The fields of the publisher report that the native rows read, on the capture's clock.
	const reports = [];
	const report = () => {
		const { estimatedSendRate: rate, bytesSent: sentBytes, packetsLost: lostPackets } = connection.sample.peek() ?? {};
		reports.push({
			at_ms: performance.timeOrigin + performance.now() + offset,
			transport: { rate, sentBytes, lostPackets, rtt: connection.probe.peek()?.rtt?.asMillis() },
			renditions: Object.fromEntries(layers.map(({ name, out }) => [name, out.stats.peek()])),
		});
	};

	window.play = async () => {
		const { origin, finished } = await input.play();
		await window.started(origin + offset);
		const timer = setInterval(report, 1000);
		await finished;
		// Hanging up the camera keeps the publisher from repeating its last picture.
		picture.stop();
		window.published = () => {
			clearInterval(timer);
			report();
			const stats = Object.fromEntries(layers.map(({ name, out }) => [name, out.stats.peek()]));
			if (!Object.entries(stats).some(([name, entry]) => name.startsWith("video/") && entry?.frames > 0 && entry?.bytes > 0))
				throw Error("no encoded video rung");
			return { ...session(), encoder, reports };
		};
	};
};

window.watch = async ({ minLatencyMs = null, maxLatencyMs = null } = {}) => {
	const decoder = webcodecs(VideoDecoder, "VideoDecoder", "decode");
	const audioDecoder = webcodecs(AudioDecoder, "AudioDecoder", "decode");
	const output = await media.captureCanvas();
	const canvas = document.createElement("canvas");
	canvas.style.cssText = "width:1280px;height:720px";
	document.body.append(canvas);
	// Equal bounds select a fixed delay. Any other requested bounds select the shipped
	// bounded automatic-delay mode, including one-sided bounds.
	const fixed = minLatencyMs !== null && minLatencyMs === maxLatencyMs ? minLatencyMs : null;
	const bounded = fixed === null && (minLatencyMs !== null || maxLatencyMs !== null);
	const delay = fixed !== null
		? Watch.Clock.Duration.millis(fixed)
		: bounded
			? {
					...(minLatencyMs !== null ? { min: Watch.Clock.Duration.millis(minLatencyMs) } : {}),
					...(maxLatencyMs !== null ? { max: Watch.Clock.Duration.millis(maxLatencyMs) } : {}),
			  }
			: undefined;
	const player = new Watch.Player({
		connection,
		name,
		...(delay !== undefined ? { delay } : {}),
		video: { canvas, visible: "always", backend: "2d" },
		audio: { volume: 1 },
	});
	for (const { out } of [player.video, player.audio, player.renderer]) failed(out.error);

	// Reject outside the signal if cloning or transferring a decoded frame fails.
	const unsubscribe = player.renderer.painted.subscribe(async (frame) => {
		if (frame) output.paint(frame);
	});
	const speaker = await until(player.audio.out.root, Boolean);
	await output.listen(speaker);
	const { sampleRate } = speaker.context;

	window.watched = async (origin_ms) => {
		await wait(TAIL_MS + Math.max(minLatencyMs ?? 0, maxLatencyMs ?? 0));
		unsubscribe();
		if (player.audio.out.root.peek() !== speaker) throw Error("the player replaced its audio graph");
		const { timestamps, presentation, non_silent } = await output.stop(origin_ms, offset);
		if (presentation.decoded_frames < 1) throw Error("no decoded video frames");
		if (!non_silent) throw Error("no decoded audio samples");
		const { accelerated, trimmed, ...audio } = player.audio.out.stats.peek();
		const { delay: outputDelay, maxDelay } = player.sync.out;
		const inputDelay = player.sync.in.delay.peek();
		const inputMin = inputDelay && typeof inputDelay === "object" ? inputDelay.min?.asMillis() ?? null : null;
		const inputMax = inputDelay && typeof inputDelay === "object" ? inputDelay.max?.asMillis() ?? null : null;
		const latencyBudget =
			minLatencyMs !== null || maxLatencyMs !== null
				? {
						requested_min_ms: minLatencyMs,
						requested_max_ms: maxLatencyMs,
						applied_min_ms: fixed ?? inputMin,
						applied_max_ms: fixed ?? inputMax ?? maxDelay.peek().asMillis(),
					}
				: undefined;
		return {
			...session(),
			timestamps,
			sampleRate,
			presentation,
			...(latencyBudget ? { latency_budget: latencyBudget } : {}),
			decoder,
			audioDecoder,
			renditions: Object.entries(player.broadcast.out.catalog.peek().video.renditions).map(([name, config]) => ({
				name,
				codec: config.codec,
				width: config.codedWidth,
				height: config.codedHeight,
			})),
			codecs: { video: player.video.source.out.config.peek().codec, audio: player.audio.source.out.config.peek().codec },
			player: {
				delay_ms: outputDelay.peek().asMillis(),
				max_delay_ms: maxDelay.peek().asMillis(),
				video: player.video.out.stats.peek(),
				audio: { ...audio, accelerated_ms: accelerated.asMillis(), trimmed_ms: trimmed.asMillis() },
			},
		};
	};
};
