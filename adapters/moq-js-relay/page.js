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

let connection;
let sessions = 0;
let media;
let offset;
window.connect = async ({ endpoint, pin }) => {
	media = await import(new URL("media.mjs", location.href).href);
	offset = await media.monotonic();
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

window.publish = async (ladder) => {
	const encoder = observe(VideoEncoder, "encode");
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
			return { ...session(), encoder: encoder(), reports };
		};
	};
};

window.watch = async ({ minLatencyMs = null, maxLatencyMs = null } = {}) => {
	const decoder = observe(VideoDecoder, "decode");
	const audioDecoder = observe(AudioDecoder, "decode");
	const output = await media.capture();
	const canvas = document.createElement("canvas");
	canvas.style.cssText = "width:1280px;height:720px";
	document.body.append(canvas);
	// `@moq/watch` supports `"auto"` or a fixed duration (no bounded auto yet: moq#13803).
	const fixed = minLatencyMs !== null && minLatencyMs === maxLatencyMs ? minLatencyMs : null;
	const player = new Watch.Player({
		origin: connection.origin,
		name,
		...(fixed !== null ? { delay: Watch.Clock.Duration.millis(fixed) } : {}),
		video: { canvas, visible: "always", backend: "2d" },
		audio: { volume: 1 },
		viewer: { viewers: connection.viewers },
	});
	for (const { out } of [player.video, player.audio, player.renderer]) failed(out.error);

	// The player paints the moment its clock releases a picture, for the display's next refresh. Give
	// the shared capture that same picture at that moment, still at the size the decoder produced.
	const screen = new MediaStreamTrackGenerator({ kind: "video" });
	const writer = screen.writable.getWriter();
	let painted = 0;
	player.renderer.painted.subscribe((frame) => {
		if (!frame) return;
		painted++;
		writer.write(frame.clone()).catch((error) => void Promise.reject(error));
	});
	output.attach(screen);

	// The speaker's samples, as the player renders them. The source is mono.
	const speaker = await until(player.audio.out.root, Boolean);
	const tap = new MediaStreamAudioDestinationNode(speaker.context, { channelCount: 1, channelCountMode: "explicit" });
	speaker.connect(tap);
	const { sampleRate } = speaker.context;
	output.attach(tap.stream.getAudioTracks()[0], sampleRate);

	window.watched = async (origin_ms) => {
		await wait(TAIL_MS + (fixed ?? 0));
		const { timestamps, presentation } = await output.stop(origin_ms, offset);
		if (player.audio.out.root.peek() !== speaker) throw Error("the player replaced its audio graph");
		if (timestamps.video.length !== painted)
			throw Error(`captured ${timestamps.video.length} of the ${painted} pictures the player painted`);
		const { accelerated, trimmed, ...audio } = player.audio.out.stats.peek();
		const { delay, maxDelay } = player.sync.out;
		const latencyBudget =
			minLatencyMs !== null || maxLatencyMs !== null
				? {
						requested_min_ms: minLatencyMs,
						requested_max_ms: maxLatencyMs,
						applied_min_ms: fixed,
						applied_max_ms: fixed,
					}
				: undefined;
		return {
			...session(),
			timestamps,
			sampleRate,
			presentation,
			...(latencyBudget ? { latency_budget: latencyBudget } : {}),
			decoder: decoder(),
			audioDecoder: audioDecoder(),
			renditions: Object.entries(player.broadcast.out.catalog.peek().video.renditions).map(([name, config]) => ({
				name,
				codec: config.codec,
				width: config.codedWidth,
				height: config.codedHeight,
			})),
			codecs: { video: player.video.source.out.config.peek().codec, audio: player.audio.source.out.config.peek().codec },
			player: {
				delay_ms: delay.peek().asMillis(),
				max_delay_ms: maxDelay.peek().asMillis(),
				video: player.video.out.stats.peek(),
				audio: { ...audio, accelerated_ms: accelerated.asMillis(), trimmed_ms: trimmed.asMillis() },
			},
		};
	};
};
