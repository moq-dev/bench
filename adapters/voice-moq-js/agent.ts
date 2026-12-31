/**
 * The server side of a Voice AI call: `@moq/net` and `@moq/hang` without a browser.
 *
 * Direct accepts the caller's WebTransport session itself. Relay dials the relay the caller also
 * dials. Everything after the session is shared, so the hop is the only difference between rows.
 */
import { appendFileSync, existsSync, readFileSync, readlinkSync, renameSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { Libav } from "@moq/browser";
import { Duration } from "@moq/clock";
import * as Catalog from "@moq/hang/catalog";
import * as Container from "@moq/hang/container";
import * as Json from "@moq/json";
import * as Moq from "@moq/net";
import { install, Server } from "@moq/web-transport";
import { monotonic, wait } from "./clock";
import type { Chunk, Script } from "./synthesizer";

const RATE = 48_000;
const FRAME = 960;
const FRAME_US = 20_000;

const config = JSON.parse(process.argv[2]);

// Loaded up front, so its startup never delays the reply.
const synthesizer = new Worker(new URL("./synthesizer.js", import.meta.url));

/** Publish a control file whole, so the other role never reads half of one. */
function signal(name: string, value: unknown) {
	const path = join(config.control, name);
	writeFileSync(`${path}.tmp`, JSON.stringify(value));
	renameSync(`${path}.tmp`, path);
}

async function received(name: string) {
	const path = join(config.control, name);
	while (!existsSync(path)) await wait(5);
	return JSON.parse(readFileSync(path, "utf8"));
}

/**
 * Settle that the turn ends with a reply, unless the caller already gave up on it. The caller settles the
 * same link, which is created whole, so a late answer can never cross a hang-up. Epoch 3 has no such end.
 */
function answers() {
	if (config.epoch < 4) return true;
	try {
		symlinkSync("reply", join(config.control, "turn"));
		return true;
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === "EEXIST") return false;
		throw error;
	}
}

/** Resolve once the caller gives up on the call, which may be never. */
async function abandoned() {
	for (;;) {
		try {
			if (readlinkSync(join(config.control, "turn")) === "abort") return;
		} catch {
			// Nobody has settled the turn yet.
		}
		await wait(10);
	}
}

// Compiling the codec blocks the event loop, so finish before opening any session.
if (globalThis.AudioEncoder || !(await Libav.polyfill())) throw new Error("expected libav.js WebCodecs");
install();
/** Check the libav.js constructors selected for this process without wrapping their prototypes. */
function webcodecs(name: "AudioEncoder" | "AudioDecoder", method: "encode" | "decode") {
	const constructor = globalThis[name] as unknown as {
		name?: string;
		prototype?: Record<string, unknown>;
	} | undefined;
	if (typeof constructor !== "function" || typeof constructor.prototype?.[method] !== "function")
		throw new Error(`missing libav.js ${name}`);
	return `libav.js ${constructor.name || name}`;
}
const encoding = webcodecs("AudioEncoder", "encode");
const decoding = webcodecs("AudioDecoder", "decode");

const uplink = new Moq.Origin.Producer();
const downlink = new Moq.Origin.Producer();
const sessions: { version: string; transport: string }[] = [];
const observe = (session: Moq.Connection.Session) =>
	sessions.push({ version: session.version, transport: session.transport });

const voice: Catalog.AudioConfig = {
	codec: "opus",
	container: { kind: "legacy" },
	sampleRate: Catalog.u53(RATE),
	numberOfChannels: Catalog.u53(1),
	bitrate: Catalog.u53(config.bitrate),
};
const route = downlink.route(Moq.Path.from("agent.hang"));
const catalog = route.broadcast.createTrack(Catalog.TRACK, {
	timescale: Moq.Time.Timescale.MILLI,
	compression: "deflate",
});
const speech = route.broadcast.createTrack("audio", Container.trackInfo({ priority: Catalog.PRIORITY.audio }));
if (!catalog || !speech) throw new Error("tracks already exist");
new Json.Snapshot.Producer<Catalog.Root>({ track: catalog, deltas: false }).update(
	Catalog.encode({ audio: { renditions: { audio: voice } } } as Catalog.Root),
	Moq.Time.Timestamp.fromInstant(Moq.Clock.now()),
);
route.announce();

let local: string;
if (config.listen) {
	const server = Server.bind(config.listen, readFileSync(config.cert), readFileSync(config.key));
	const { host, port } = server.localAddress;
	local = host + ":" + port;
	void (async () => {
		for (;;) {
			const request = await server.accept();
			if (!request) return;
			const url = new URL(await request.url);
			const transport = (await request.ok()) as unknown as WebTransport;
			// A dead dial must not stop the caller's next one.
			void Moq.Connection.accept({ transport, url, publish: downlink.consume(), consume: uplink }).then(
				observe,
				(error) => console.error("refused session", error),
			);
		}
	})();
} else {
	local = new URL(config.connect).host;
	observe(
		await Moq.Connection.connect({
			url: new URL(config.connect),
			publish: downlink.consume(),
			consume: uplink,
			websocket: false,
			webtransport: { serverCertificateHashes: [{ algorithm: "sha-256", value: Buffer.from(config.pin, "hex") }] },
		}),
	);
}
console.log("listening " + local);

/** Start the scripted reply and yield each chunk once the synthesizer hands it over. */
function synthesize() {
	return new ReadableStream<Chunk>({
		start(chunks) {
			synthesizer.onmessage = ({ data }: MessageEvent<Chunk | null>) => (data ? chunks.enqueue(data) : chunks.close());
			synthesizer.onerror = ({ message }) => chunks.error(new Error(`synthesizer failed: ${message}`));
			synthesizer.postMessage({ reply: config.reply, speed: config.tts_speed } satisfies Script);
		},
	});
}

/** Speak the scripted reply as it is synthesized: future-dated and faster than it plays. */
async function reply() {
	const writer = new Container.Legacy.Producer(speech as Moq.Track.Producer, new Container.Legacy.Format("audio"));
	const spans: number[] = [];
	const stats = { bytes: 0, frames: 0 };
	let base = 0;
	let failure: unknown;
	const encoder = new AudioEncoder({
		output: (chunk) => {
			// libopus dates its look-ahead before the input, so stamp by submission order.
			const at = spans.shift();
			// Flushing the look-ahead adds one packet past the input.
			const start = at ?? stats.frames * FRAME_US;
			const first = stats.frames % 5 === 0;
			writer.encode(chunk, Duration.micros(base + start), first);
			stats.frames++;
			stats.bytes += chunk.byteLength;
			if (stats.frames % 5 === 0) writer.cut(Duration.micros(base + start + FRAME_US));
		},
		error: (error) => {
			failure = error;
		},
	});
	encoder.configure({ codec: "opus", sampleRate: RATE, numberOfChannels: 1, bitrate: config.bitrate });
	const handoffs: number[] = [];
	for await (const { at, samples } of synthesize()) {
		if (!handoffs.length) {
			base = Math.round(at * 1000);
			appendFileSync(config.events_out, JSON.stringify({ event: "first_audio", monotonic_ms: at }) + "\n");
			// The caller uses the same origin for its downlink timestamps.
			signal("reply", { monotonic_ms: at });
		}
		if (failure) throw failure;
		const timestamp = handoffs.length * FRAME_US;
		handoffs.push(at);
		spans.push(timestamp);
		encoder.encode(
			new AudioData({
				format: "f32-planar",
				sampleRate: RATE,
				numberOfChannels: 1,
				numberOfFrames: FRAME,
				timestamp,
				data: samples,
			}),
		);
		// Queued chunks would otherwise run back to back, and the session could send none of them.
		await wait(0);
	}
	await encoder.flush();
	if (failure) throw failure;
	writer.finish();
	const origin = handoffs[0];
	return { origin, delivered_ms: monotonic() - origin, handoffs, ...stats };
}

/** Follow the caller's microphone, decoding each packet live and giving up on a missing group only past the latency budget. */
async function listen(subscribed: () => void) {
	const budget = Duration.millis(config.max_latency_ms);
	const delay: Container.Delay = { max: budget };
	const following = uplink.follow(Moq.Path.from("caller.hang"));
	const blocks: Int16Array[] = [];
	const arrivals: number[] = [];
	const timestamps: number[] = [];
	const gaps: { after: number; ms: number }[] = [];
	let uplinkBytes = 0;
	let failure: unknown;
	const decoder = new AudioDecoder({
		output: (data) => {
			const at = monotonic();
			const samples = new Float32Array(data.numberOfFrames);
			data.copyTo(samples, { planeIndex: 0, format: "f32-planar" });
			blocks.push(Int16Array.from(samples, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32768)))));
			arrivals.push(at);
			data.close();
		},
		error: (error) => {
			failure = error;
		},
	});
	decoder.configure({ codec: "opus", sampleRate: RATE, numberOfChannels: 1 });
	let last = Number.NEGATIVE_INFINITY;
	let subscriptions = 0;
	let config_: Catalog.AudioConfig | undefined;
	const expired = Symbol("recovery timeout");
	const timeout = config.epoch >= 4
		? received("utterance_started").then(({ monotonic_ms }: { monotonic_ms: number }) =>
				new Promise<symbol>((resolve) => {
					const delay = Math.max(0, monotonic_ms + config.prompt_ms + config.recovery_timeout_ms - monotonic());
					setTimeout(() => resolve(expired), delay);
				}),
			)
		: new Promise<symbol>(() => {});
	let timedOut = false;
	let outage = false;
	const hangup =
		config.epoch >= 4 && !config.overlap
			? abandoned().then(() => {
					outage = true;
				})
			: undefined;
	/** Wait for the call, or for the caller to give up on it. Check `outage` afterwards. */
	const orHangup = <T>(event: Promise<T>): Promise<T | undefined> =>
		hangup ? Promise.race([event, hangup.then(() => undefined)]) : event;
	while (!outage) {
		let broadcast = following.active.peek();
		while (!broadcast && !outage) {
			await orHangup(following.active.changed());
			broadcast = following.active.peek();
		}
		if (outage || !broadcast) break;
		let finished = false;
		let root: Json.Snapshot.Consumer<Catalog.Root> | undefined;
		let track: Moq.Track.Subscriber | undefined;
		let consumer: Container.Consumer | undefined;
		try {
			root = new Json.Snapshot.Consumer<Catalog.Root>({
				track: broadcast.track(Catalog.TRACK),
				schema: Catalog.RootSchema,
				priority: Catalog.PRIORITY.catalog,
			});
			let entry: [string, Catalog.AudioConfig] | undefined;
			while (!entry) {
				const next = await orHangup(root.latest());
				if (outage) break;
				if (!next) throw new Error("caller catalog ended");
				entry = Object.entries(next.value.audio?.renditions ?? {})[0];
			}
			// The caller gave up before this session's catalog came.
			if (!entry) break;
			const [id, rendition] = entry;
			if (rendition.codec !== "opus" || rendition.container.kind !== "legacy") throw new Error("expected Opus");
			config_ = rendition;
			track = broadcast.track(Catalog.track(rendition, id)).subscribe(
				Container.subscription(delay, {
					// Speech is transcribed in order, so a backlog is worth reading from its start.
					ranges: [{ priority: Catalog.PRIORITY.audio, order: "ascending" }],
				}),
			);
			subscriptions++;
			subscribed();
			signal("budget", { max_latency_ms: delay.max?.asMillis() });
			consumer = new Container.Consumer(track, { format: new Container.Legacy.Format(rendition), delay });
			// Container.Consumer owns the subscriber after construction. Keep the local reference only
			// so a constructor failure can close the subscription that was created immediately before it.
			track = undefined;
			for (;;) {
				const next = await Promise.race([orHangup(consumer.next()), timeout]);
				if (next === expired) {
					timedOut = true;
					finished = true;
					break;
				}
				if (!next || outage) break;
				if (failure) throw failure;
				if (next.kind === "gap") gaps.push({ after: timestamps.length, ms: next.duration.asMillis() });
				if (next.kind !== "frame" || !next.frame.payload.byteLength) continue;
				const timestamp = next.frame.timestamp.asMicros();
				// A resubscription after a roam replays what the budget still covers.
				if (timestamp <= last) continue;
				last = timestamp;
				const payload = next.frame.payload.slice();
				const index = timestamps.length;
				timestamps.push(timestamp);
				uplinkBytes += payload.byteLength;
				try {
					decoder.decode(new EncodedAudioChunk({ type: "key", data: payload, timestamp: index * FRAME_US }));
				} catch (error) {
					failure = error;
					throw error;
				}
			}
			// A track that broke off instead of finishing throws from next().
			finished = !outage;
		} catch (error) {
			if (failure) throw failure;
			if (decoder.state === "closed") throw error;
			console.error("uplink interrupted", error);
		} finally {
			// Close the reader and any subscription whose ownership was not transferred after an
			// interrupted track or a constructor failure.
			try { consumer?.close(); } catch (error) { console.error("failed to close consumer", error); }
			try { track?.close(); } catch (error) { console.error("failed to close track", error); }
			try { root?.close(); } catch (error) { console.error("failed to close root", error); }
		}
		if (finished) {
			if (timedOut) break;
			outage = !config.overlap && !answers();
			break;
		}
		if (!outage && following.active.peek() === broadcast) await orHangup(following.active.changed());
	}
	following.close();
	await decoder.flush();
	if (failure) throw failure;
	if (blocks.length !== timestamps.length || blocks.some((block) => block.length !== FRAME))
		throw new Error(`decoded ${blocks.length} blocks from ${timestamps.length} packets`);
	return {
		outage,
		timed_out: timedOut,
		blocks,
		arrivals,
		timestamps,
		uplinkBytes,
		gaps,
		subscriptions,
		rendition: config_,
		max_latency_ms: delay.max?.asMillis(),
	};
}

// A phone agent answers once the caller's turn ends. Echo needs the caller to interrupt a reply.
let speaking: ReturnType<typeof reply> | undefined;
const heard = await listen(() => {
	if (config.overlap) speaking ??= received("recording").then(reply);
});
if (heard.outage || heard.timed_out) {
	const origin = (await received("utterance_started")).monotonic_ms;
	if (heard.timed_out) signal("abort", { event: "abort", monotonic_ms: origin });
	await received("done");
	writeFileSync(config.pcm, Buffer.concat(heard.blocks.map((block) => Buffer.from(block.buffer))));
	writeFileSync(config.result, JSON.stringify({
		arrivals: heard.arrivals,
		timestamps: heard.timestamps,
		uplink_bytes: heard.uplinkBytes,
		gaps: heard.gaps,
		subscriptions: heard.subscriptions,
		rendition: heard.rendition,
		max_latency_ms: heard.max_latency_ms,
		timed_out: heard.timed_out,
		reply: { origin, delivered_ms: 0, handoffs: [], bytes: 0, frames: 0 },
		sessions,
		encoder_backend: null,
		decoder_backend: heard.blocks.length ? decoding : null,
		bun: Bun.version,
	}));
	process.exit(0);
}
const spoken = await (speaking ?? reply());
await received("done");
writeFileSync(config.pcm, Buffer.concat(heard.blocks.map((block) => Buffer.from(block.buffer))));
writeFileSync(
	config.result,
	JSON.stringify({
		arrivals: heard.arrivals,
		timestamps: heard.timestamps,
		uplink_bytes: heard.uplinkBytes,
		gaps: heard.gaps,
		subscriptions: heard.subscriptions,
		rendition: heard.rendition,
		max_latency_ms: heard.max_latency_ms,
		timed_out: heard.timed_out,
		reply: spoken,
		sessions,
		encoder_backend: heard.outage || spoken.frames === 0 ? null : encoding,
		decoder_backend: heard.blocks.length ? decoding : null,
		bun: Bun.version,
	}),
);
// The native transport can crash in its exit teardown, after everything above is on disk.
process.exit(0);
