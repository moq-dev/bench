/**
 * The server side of a Voice AI call: `@moq/net` and `@moq/hang` without a browser.
 *
 * Direct accepts the caller's WebTransport session itself. Relay dials the relay the caller also
 * dials. Everything after the session is shared, so the hop is the only difference between rows.
 */
import { dlopen } from "bun:ffi";
import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { Libav } from "@moq/browser";
import { Duration } from "@moq/clock";
import * as Catalog from "@moq/hang/catalog";
import * as Container from "@moq/hang/container";
import * as Json from "@moq/json";
import * as Moq from "@moq/net";
import { install, Server } from "@moq/web-transport";

const RATE = 48_000;
const FRAME = 960;
const FRAME_US = 20_000;

const config = JSON.parse(process.argv[2]);

// Bun counts process.hrtime from its own start, and the runner needs CLOCK_MONOTONIC.
const libc = dlopen("libc.so.6", { clock_gettime: { args: ["i32", "ptr"], returns: "i32" } });
const CLOCK_MONOTONIC = 1;
const timespec = new BigInt64Array(2);
function monotonic() {
	if (libc.symbols.clock_gettime(CLOCK_MONOTONIC, timespec)) throw new Error("clock_gettime failed");
	return Number(timespec[0]) * 1000 + Number(timespec[1]) / 1e6;
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));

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

function pcm(path: string): Float32Array {
	const wav = readFileSync(path);
	const at = wav.indexOf("data") + 8;
	const samples = new Int16Array(wav.buffer.slice(wav.byteOffset + at, wav.byteOffset + at + wav.readUInt32LE(at - 4)));
	return Float32Array.from(samples, (sample) => sample / 32768);
}

/** Record which WebCodecs implementation actually ran. */
function backend(name: "AudioEncoder" | "AudioDecoder", method: string) {
	const prototype = globalThis[name].prototype as unknown as Record<string, (...args: unknown[]) => unknown>;
	const original = prototype[method];
	let used = false;
	prototype[method] = function (...args) {
		used = true;
		return original.apply(this, args);
	};
	return () => {
		if (!used) throw new Error(`no ${name}.${method} calls`);
		return `libav.js ${name}`;
	};
}

// Compiling the codec blocks the event loop, so finish before opening any session.
if (globalThis.AudioEncoder || !(await Libav.polyfill())) throw new Error("expected libav.js WebCodecs");
install();
const encoding = backend("AudioEncoder", "encode");
const decoding = backend("AudioDecoder", "decode");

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
	Moq.Time.Timestamp.now(),
);
route.announce();

if (config.listen) {
	const server = Server.bind(config.listen, readFileSync(config.cert), readFileSync(config.key));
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
	observe(
		await Moq.Connection.connect({
			url: new URL(config.connect),
			publish: downlink.consume(),
			consume: uplink,
			websocket: { enabled: false },
			webtransport: { serverCertificateHashes: [{ algorithm: "sha-256", value: Buffer.from(config.pin, "hex") }] },
		}),
	);
}
console.log("listening");

/** Speak the scripted reply as the shared synthesis schedule hands it over: future-dated and faster than it plays. */
async function reply() {
	const samples = pcm(config.reply);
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
	const origin = monotonic();
	base = Math.round(origin * 1000);
	signal("reply", { monotonic_ms: origin });
	const handoffs = [origin];
	for (let i = 0; i < samples.length; i += FRAME) {
		if (i) {
			// Timers can fire early, and nothing exists before it is synthesized.
			const due = origin + i / 48 / config.tts_speed;
			while (monotonic() < due) await wait(due - monotonic());
			handoffs.push(monotonic());
		}
		if (failure) throw failure;
		const data = new Float32Array(FRAME);
		data.set(samples.subarray(i, i + FRAME));
		spans.push((i / FRAME) * FRAME_US);
		encoder.encode(
			new AudioData({
				format: "f32-planar",
				sampleRate: RATE,
				numberOfChannels: 1,
				numberOfFrames: FRAME,
				timestamp: (i / FRAME) * FRAME_US,
				data,
			}),
		);
	}
	await encoder.flush();
	if (failure) throw failure;
	writer.finish();
	return { origin, delivered_ms: monotonic() - origin, handoffs, ...stats };
}

/** Follow the caller's microphone, giving up on a missing group only past the latency budget. */
async function listen(subscribed: () => void) {
	const budget = Duration.millis(config.max_latency_ms);
	const delay: Container.Delay = { min: budget, max: budget };
	const following = uplink.follow(Moq.Path.from("caller.hang"));
	const packets: { at: number; payload: Uint8Array }[] = [];
	const gaps: { after: number; ms: number }[] = [];
	let last = Number.NEGATIVE_INFINITY;
	let subscriptions = 0;
	let config_: Catalog.AudioConfig | undefined;
	for (;;) {
		let broadcast = following.active.peek();
		while (!broadcast) {
			await following.active.changed();
			broadcast = following.active.peek();
		}
		let finished = false;
		try {
			const root = new Json.Snapshot.Consumer<Catalog.Root>({
				track: broadcast.track(Catalog.TRACK),
				schema: Catalog.RootSchema,
				priority: Catalog.PRIORITY.catalog,
			});
			let entry: [string, Catalog.AudioConfig] | undefined;
			while (!entry) {
				const next = await root.latest();
				if (!next) throw new Error("caller catalog ended");
				entry = Object.entries(next.value.audio?.renditions ?? {})[0];
			}
			const [id, rendition] = entry;
			if (rendition.codec !== "opus" || rendition.container.kind !== "legacy") throw new Error("expected Opus");
			config_ = rendition;
			const track = broadcast.track(Catalog.track(rendition, id)).subscribe(
				Container.subscription(delay, {
					// Speech is transcribed in order, so a backlog is worth reading from its start.
					ranges: [{ priority: Catalog.PRIORITY.audio, order: "ascending" }],
				}),
			);
			subscriptions++;
			subscribed();
			signal("budget", { max_latency_ms: delay.max?.asMillis() });
			const consumer = new Container.Consumer(track, { format: new Container.Legacy.Format(rendition), delay });
			for (;;) {
				const next = await consumer.next();
				if (!next) break;
				if (next.kind === "gap") gaps.push({ after: packets.length, ms: next.duration.asMillis() });
				if (next.kind !== "frame" || !next.frame.payload.byteLength) continue;
				const timestamp = next.frame.timestamp.asMicros();
				// A resubscription after a roam replays what the budget still covers.
				if (timestamp <= last) continue;
				last = timestamp;
				packets.push({ at: monotonic(), payload: next.frame.payload.slice() });
			}
			// A track that broke off instead of finishing throws from next().
			finished = true;
			root.close();
		} catch (error) {
			console.error("uplink interrupted", error);
		}
		if (finished) break;
		if (following.active.peek() === broadcast) await following.active.changed();
	}
	following.close();
	return { packets, gaps, subscriptions, rendition: config_, max_latency_ms: delay.max?.asMillis() };
}

async function decode(packets: { payload: Uint8Array }[]) {
	const blocks: Int16Array[] = [];
	let failure: unknown;
	const decoder = new AudioDecoder({
		output: (data) => {
			const samples = new Float32Array(data.numberOfFrames);
			data.copyTo(samples, { planeIndex: 0, format: "f32-planar" });
			blocks.push(Int16Array.from(samples, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32768)))));
			data.close();
		},
		error: (error) => {
			failure = error;
		},
	});
	decoder.configure({ codec: "opus", sampleRate: RATE, numberOfChannels: 1 });
	packets.forEach(({ payload }, i) => {
		decoder.decode(new EncodedAudioChunk({ type: "key", data: payload, timestamp: i * FRAME_US }));
	});
	await decoder.flush();
	if (failure) throw failure;
	if (blocks.length !== packets.length || blocks.some((block) => block.length !== FRAME))
		throw new Error(`decoded ${blocks.length} blocks from ${packets.length} packets`);
	return blocks;
}

// A phone agent answers once the caller's turn ends. Echo needs the caller to interrupt a reply.
let speaking: ReturnType<typeof reply> | undefined;
const heard = await listen(() => {
	if (config.overlap) speaking ??= received("recording").then(reply);
});
const spoken = await (speaking ?? reply());
await received("done");
const blocks = await decode(heard.packets);
writeFileSync(config.pcm, Buffer.concat(blocks.map((block) => Buffer.from(block.buffer))));
writeFileSync(
	config.result,
	JSON.stringify({
		arrivals: heard.packets.map(({ at }) => at),
		uplink_bytes: heard.packets.reduce((sum, { payload }) => sum + payload.byteLength, 0),
		gaps: heard.gaps,
		subscriptions: heard.subscriptions,
		rendition: heard.rendition,
		max_latency_ms: heard.max_latency_ms,
		reply: spoken,
		sessions,
		encoder_backend: encoding(),
		decoder_backend: decoding(),
		bun: Bun.version,
	}),
);
// The native transport can crash in its exit teardown, after everything above is on disk.
process.exit(0);
