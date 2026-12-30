// The caller's browser: @moq/publish for the microphone and @moq/watch for the speaker.
import * as Publish from "@moq/publish";
import * as Watch from "@moq/watch";
import { SpeakerClock } from "../chromium/speaker.mjs";

const { Duration } = Publish.Clock;
/** The speech corpus and Opus both run at 48 kHz. */
const RATE = 48000;
/** How long a live encoder sends nothing before it counts as drained: ten packets. */
const HUSH_MS = 200;
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
const decode = (wav, rate) =>
	new OfflineAudioContext(1, 1, rate).decodeAudioData(Uint8Array.fromBase64(wav).buffer);

function until(signal, accept) {
	return new Promise((resolve) => {
		let dispose;
		const check = (value) => {
			if (!accept(value)) return false;
			dispose?.();
			resolve(value);
			return true;
		};
		if (!check(signal.peek())) dispose = signal.subscribe(check);
	});
}

// Observe real WebCodecs calls, not capability probes that only configure a codec.
function observe(type, method) {
	const original = type.prototype[method];
	const observed = {
		get used() {
			return Boolean(this.codec);
		},
		get name() {
			if (!this.codec) throw Error(`no ${method} calls`);
			return `WebCodecs ${this.codec.constructor.name}`;
		},
	};
	type.prototype[method] = function (...args) {
		observed.codec = this;
		observed.at = performance.now();
		return original.apply(this, args);
	};
	return observed;
}

const worklet = (body) => URL.createObjectURL(new Blob([body], { type: "text/javascript" }));
const TAP = `
	let missing = 0;
	globalThis[Symbol.for("@moq/watch/rendered")] = (_frame, samples) => { missing = samples; };
	registerProcessor("tap", class extends AudioWorkletProcessor {
		process(inputs) {
			this.port.postMessage({ time: currentTime, samples: inputs[0][0]?.slice() ?? new Float32Array(128), missing });
			missing = 0;
			return true;
		}
	});`;

window.call = (options) => {
	// A signal swallows what its subscribers throw, so failures end the call here.
	const { promise, reject } = Promise.withResolvers();
	const watch = (signal) => signal.subscribe((error) => error && reject(error));
	return Promise.race([promise, converse(options, watch)]);
};

async function converse(options, watch) {
	const encoding = observe(AudioEncoder, "encode");
	const packets = observe(EncodedAudioChunk, "copyTo");
	const decoding = observe(AudioDecoder, "decode");
	// A real echo comes back through the sound card, which may not run at 48 kHz.
	const rate = options.room || options.echo ? new AudioContext().sampleRate : RATE;
	const near = await decode(options.near, rate);
	const frame = rate / 50;
	const dialed = performance.now();
	const connection = new Publish.Net.Connection({
		url: new URL(options.url),
		websocket: { enabled: false },
		webtransport: {
			serverCertificateHashes: [{ algorithm: "sha-256", value: Uint8Array.fromHex(options.pin) }],
		},
	});
	watch(connection.error);
	const sessions = [];
	let interrupted;
	connection.status.subscribe((status) => {
		if (status === "connected") sessions.push(performance.now());
		// The library's own notice that a live session broke.
		else if (sessions.length) interrupted ??= performance.now();
	});
	const transports = new Set();
	connection.transport.subscribe((transport) => transport && transports.add(transport));

	// Microphone. Epoch 4 uses the same PulseAudio room as the other browser rows. The track is
	// intentionally uncancelled so this remains a measured baseline until an upstream Wasm AEC is
	// available. Epoch 3 keeps its synthetic Web Audio room below unchanged.
	let microphone;
	let roomTrack;
	let captureSettings;
	let source;
	if (options.room) {
		const stream = await navigator.mediaDevices.getUserMedia({
			audio: {
				sampleRate: RATE, channelCount: 1,
				echoCancellation: false, noiseSuppression: false, autoGainControl: false,
			},
		});
		[roomTrack] = stream.getAudioTracks();
		if (!roomTrack) throw Error("the Epoch 4 room did not provide a microphone track");
		captureSettings = roomTrack.getSettings();
		source = {
			track: roomTrack,
			kind: "voice",
		};
	} else {
		source = {
			samples: new ReadableStream({ start: (controller) => (microphone = controller) }),
			sampleRate: rate,
			channelCount: 1,
			// What `Publish.Source.Microphone` says about a real one.
			kind: "voice",
		};
	}
	// Keep the complete device settings above, while asking the shipped capture path to preserve the
	// mono Voice contract if a browser reports a wider source despite the exact room constraints.
	const capture = new Publish.Audio.Capture({ source, channelCount: 1 });
	const broadcast = new Publish.Broadcast({
		origin: connection.origin,
		name: Publish.Net.Path.from("caller.hang"),
	});
	const encoder = new Publish.Audio.Encoder("audio", {
		broadcast,
		capture,
		bandwidth: connection.allocator,
		config: { codec: { mime: "opus", bitrate: options.bitrate } },
	});

	// Speaker.
	const player = new Watch.Player({
		origin: connection.origin,
		name: Publish.Net.Path.from("agent.hang"),
		lookahead: Duration.millis(options.lookahead_ms),
		audio: { volume: 1 },
		viewer: { viewers: connection.viewers },
	});
	watch(encoder.out.error);
	watch(player.audio.out.error);

	const speaker = { blocks: [], clock: new SpeakerClock(), missing: 0, closed: false };
	const recording = Promise.withResolvers();
	const speaking = Promise.withResolvers();
	const tapped = until(player.audio.out.root, Boolean).then(async (root) => {
		const { context } = root;
		await context.audioWorklet.addModule(worklet(TAP));
		const tap = new AudioWorkletNode(context, "tap", { numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
		let started = false;
		let samples = 0;
		const { clock } = speaker;
		const heard = (time) => clock.heard(time);
		tap.port.onmessage = ({ data }) => {
			// A mark past the last recorded sample would date nothing.
			if (speaker.closed) return;
			clock.read(context.getOutputTimestamp(), data.time, samples);
			// A suspended context can report no latency.
			if (context.state === "running" && context.outputLatency > 0) speaker.output = context.outputLatency;
			if (!clock.running) return;
			recording.resolve();
			if (!started && data.samples.some((x) => Math.abs(x) > 0.001)) {
				started = true;
				const first = heard(data.time);
				speaking.resolve(data.time);
				// The tap runs ahead of the speaker. Report the sample once it is audible.
				void wait(first - performance.now()).then(() => window.report("first_playout", first));
			}
			speaker.end = data.time + data.samples.length / context.sampleRate;
			if (started) speaker.missing += data.missing;
			samples += data.samples.length;
			speaker.blocks.push(Int16Array.from(data.samples, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32768)))));
		};
		root.connect(tap);
		return { root, heard };
	});

	const pts = (at) => Publish.MediaClock.now().asMicros() + (at - performance.now()) * 1000;
	let last;
	// Whether the turn never got through, so that nobody replies.
	let outage = false;
	const speak = (samples, timestamp) => {
		last = timestamp;
		microphone.enqueue(
			new AudioData({
				format: "f32-planar",
				sampleRate: rate,
				numberOfChannels: 1,
				numberOfFrames: frame,
				timestamp: Math.round(timestamp),
				data: samples,
			}),
		);
	};
	// A microphone stays open until its last word is on its way: while the call is down, or while a
	// resampler holds the end of it. A voice's silence is never sent, so the word has also left once a
	// live encoder goes quiet. Closing the broadcast then finishes the track, which is how the agent
	// hears the turn end.
	const hush = async () => {
		const word = last;
		const quiet = performance.now();
		let live = quiet;
		for (let i = 1; ; i++) {
			await wait(quiet + i * 20 - performance.now());
			if (outage) break;
			// Opus dates a packet up to its 6.5 ms look-ahead early.
			if (packets.codec?.timestamp > word - 10000) break;
			if (!encoder.out.active.peek()) live = performance.now();
			if (performance.now() - Math.max(live, packets.at ?? 0) > HUSH_MS) break;
			speak(new Float32Array(frame), word + i * 20000);
		}
		broadcast.close();
	};

	// A cold call speaks as it dials. Otherwise wait until the agent listens and the speaker records.
	let announced;
	if (!options.cold) {
		await until(encoder.out.active, Boolean);
		await recording.promise;
		// The player clears its catalog on disconnect. Keep what this session negotiated.
		if (options.recovery_ms && !options.echo) announced = await until(player.audio.source.out.config, Boolean);
		window.report("recording", performance.now());
	}
	let origin;
	let hangup;
	let hushed;
	if (options.room) {
		// room.py injects the pinned near-end clip after it observes the reply. The browser only
		// forwards that real device track, then closes it after the remote reply has drained.
		origin = options.cold ? dialed : performance.now();
	} else if (options.echo) {
		// The live render tap feeds the room, and the room feeds the microphone.
		const { root, heard } = await tapped;
		const { context } = root;
		if (context.sampleRate !== rate) throw Error("the speaker and microphone share one sound card");
		const impulse = await decode(options.echo.rir, rate);
		const mono = new GainNode(context, { channelCount: 1, channelCountMode: "explicit" });
		const room = new ConvolverNode(context, { disableNormalization: true, buffer: impulse });
		// Convolution sums one product per sample, so fewer samples need a larger gain.
		const gain = new GainNode(context, { gain: (options.echo.gain * RATE) / rate });
		const air = new DelayNode(context, { maxDelayTime: 1, delayTime: options.echo.delay_ms / 1000 });
		const talker = new AudioBufferSourceNode(context, { buffer: near });
		const mic = new AudioWorkletNode(context, "tap", { numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
		root.connect(mono).connect(room).connect(gain).connect(air).connect(mic);
		talker.connect(mic);
		// The caller talks over the reply after the epoch's locked lead.
		const start = Math.ceil(((await speaking.promise) + options.echo.lead_ms / 1000) * rate) / rate;
		talker.start(start);
		origin = heard(start);
		const base = pts(origin);
		let block = new Float32Array(frame);
		let filled = 0;
		let framed = 0;
		mic.port.onmessage = ({ data }) => {
			const skip = Math.max(0, Math.round((start - data.time) * rate));
			for (let i = skip; i < data.samples.length; i++) {
				block[filled++] = data.samples[i];
				if (filled < frame) continue;
				speak(block, base + framed++ * 20000);
				block = new Float32Array(frame);
				filled = 0;
			}
		};
		await wait(origin - performance.now());
		window.report("utterance_started", origin);
		// The player keeps playing comfort noise. Keep the microphone open for the last reflection of
		// whatever the speaker recording holds, plus the frame being filled. The sound card plays the
		// recording's end well after the tap sees it.
		hangup = async () => {
			await wait(100);
			speaker.closed = true;
			await wait(heard(speaker.end) + options.echo.delay_ms + impulse.duration * 1000 + 40 - performance.now());
			mic.port.onmessage = null;
			await hush();
		};
	} else {
		origin = options.cold ? dialed : performance.now();
		const base = pts(origin);
		window.report("utterance_started", origin);
		for (let i = 0; i * frame < near.length; i++) {
			// A microphone delivers a block once it has heard all of it.
			await wait(origin + (i + 1) * 20 - performance.now());
			const block = new Float32Array(frame);
			near.copyFromChannel(block, 0, i * frame);
			speak(block, base + i * 20000);
		}
		hushed = hush();
	}

	const aec_mode = options.room
		? (captureSettings.echoCancellation ? "libwebrtc-aec3 echoCancellation" : "off")
		: (options.epoch >= 4 ? "none" : "browser-baseline");
	const { sync } = player;
	const answered = (async () => {
		await hushed;
		await tapped;
		await until(player.audio.out.stats, (stats) => stats?.frames > 0);
		return false;
	})();
	if (options.recovery_ms && !options.echo) {
		const deadline = origin + near.duration * 1000 + options.recovery_ms;
		const late = wait(deadline - performance.now()).then(() => window.giveUp());
		// An agent that already answers is worth waiting for.
		outage = await Promise.race([answered, late.then((gaveUp) => gaveUp || answered)]);
	} else {
		await answered;
	}
	if (outage) {
		speaker.closed = true;
		if (!speaker.output) throw Error("unknown audio output latency");
		const rendition = player.audio.source.out.config.peek() ?? announced;
		return {
			outage,
			interrupted,
			origin,
			dialed,
			sessions,
			transports: [...transports],
			up: encoder.out.stats.peek(),
			catalog: encoder.out.catalog.peek(),
			rendition: { codec: rendition.codec, sampleRate: rendition.sampleRate, numberOfChannels: rendition.numberOfChannels },
			lookahead_ms: null,
			presentation: { audio_output_ms: speaker.output * 1000 },
			playout: { bytes: player.audio.out.stats.peek()?.bytes ?? 0, speaker_withdrawn_ms: speaker.clock.withdrawn_ms },
			speaker: { marks: [], rate: player.audio.out.sampleRate.peek(), pcm: "" },
			encoder_backend: encoding.name,
			decoder_backend: decoding.used ? decoding.name : null,
			aec_mode,
		};
	}
	const lookahead_ms = sync.out.maxDelay.peek().sub(sync.out.delay.peek()).asMillis();
	await until(player.audio.out.ended, Boolean);
	if (options.room) {
		// Keep the track live through the far-end lead, the near-end clip, and the complete room
		// impulse response. stopRoom() writes the room capture before the track is stopped, so the
		// PulseAudio source never reports a short read while the browser is still unwinding.
		const far = speaker.clock.heard(await speaking.promise);
		const impulse = await decode(options.echo.rir, rate);
		const nearEnd = far + options.echo.lead_ms + near.duration * 1000;
		// The reply can outlast the near-end clip. Keep the device track live through whichever
		// side ends later, then through the complete acoustic tail.
		const replyEnd = speaker.end ? speaker.clock.heard(speaker.end) : far;
		const roomEnd = Math.max(nearEnd, replyEnd) + options.echo.delay_ms + impulse.duration * 1000 + 100;
		await wait(roomEnd - performance.now());
		await window.stopRoom();
		roomTrack.stop();
		broadcast.close();
	} else {
		await hangup?.();
	}
	await wait(100);
	const stats = player.audio.out.stats.peek();
	const rendition = player.audio.source.out.config.peek();
	const blob = new Blob(speaker.blocks);
	if (!speaker.output) throw Error("unknown audio output latency");
	return {
		outage,
		interrupted,
		origin,
		dialed,
		sessions,
		transports: [...transports],
		up: encoder.out.stats.peek(),
		catalog: encoder.out.catalog.peek(),
		rendition: { codec: rendition.codec, sampleRate: rendition.sampleRate, numberOfChannels: rendition.numberOfChannels },
		lookahead_ms,
		// The marks come from getOutputTimestamp(), which already counts this delay.
		presentation: { audio_output_ms: speaker.output * 1000 },
		playout: {
			delay_ms: sync.out.delay.peek().asMillis(),
			missing_ms: (speaker.missing * 1000) / player.audio.out.sampleRate.peek(),
			frames: stats.frames,
			bytes: stats.bytes,
			underruns: stats.underruns,
			skips: stats.skips,
			stalls: stats.stalls,
			late: stats.late,
			accelerated_ms: stats.accelerated.asMillis(),
			trimmed_ms: stats.trimmed.asMillis(),
			speaker_withdrawn_ms: speaker.clock.withdrawn_ms,
		},
		speaker: { marks: speaker.clock.marks, rate: player.audio.out.sampleRate.peek(), pcm: new Uint8Array(await blob.arrayBuffer()).toBase64() },
		encoder_backend: encoding.name,
		decoder_backend: decoding.name,
		capture_settings: captureSettings,
		aec_mode,
	};
}
