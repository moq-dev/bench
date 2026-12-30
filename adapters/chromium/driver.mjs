// Host one role's Chromium, for every browser row: launch it, serve its page on loopback, and join it
// to the host's clock and the files both roles share.
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { appendFileSync, createReadStream, createWriteStream, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { networkInterfaces } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { pipeline } from 'node:stream/promises';
import { setTimeout as sleep } from 'node:timers/promises';
import { publish, published } from '../control.mjs';

const { chromium } = createRequire(import.meta.url)(process.env.BENCH_PLAYWRIGHT);
const HERE = import.meta.dirname;

const FLAGS = [
	// Decode, encode and composite on the CPU in every row.
	'--disable-gpu',
	'--autoplay-policy=no-user-gesture-required',
	'--disable-background-networking',
	// Developer builds run hundreds of experiments that Chrome does not. One halves the display's
	// rate while a lone video plays, and others tune WebRTC.
	// https://chromium.googlesource.com/chromium/src/+/main/testing/variations/README.md
	'--disable-field-trial-config',
];
// A page must not reach the host's own speakers, microphone or desktop session.
const ISOLATED = {
	ALSA_CONFIG_PATH: '/dev/null', PULSE_SERVER: 'unix:/dev/null',
	DBUS_SESSION_BUS_ADDRESS: 'disabled:', DBUS_SYSTEM_BUS_ADDRESS: 'disabled:',
};

// Read the host's CLOCK_MONOTONIC in ms.
export const monotonic = () => Number(process.hrtime.bigint()) / 1e6;

// Write JSON whole, so the other role never reads half of it.
export { publish, published };

// Write mono 48 kHz PCM16.
export function writeWav(path, pcm) {
	const header = Buffer.alloc(44);
	header.write('RIFF', 0);
	header.writeUInt32LE(36 + pcm.length, 4);
	header.write('WAVEfmt ', 8);
	header.writeUInt32LE(16, 16);
	header.writeUInt16LE(1, 20);
	header.writeUInt16LE(1, 22);
	header.writeUInt32LE(48000, 24);
	header.writeUInt32LE(96000, 28);
	header.writeUInt16LE(2, 32);
	header.writeUInt16LE(16, 34);
	header.write('data', 36);
	header.writeUInt32LE(pcm.length, 40);
	writeFileSync(path, Buffer.concat([header, pcm]));
}

// Start the echo room of a Voice config (room.py), whose sound card replaces the synthetic microphone.
export async function openRoom(config) {
	const room = spawn('python3', ['-m', 'adapters.chromium.room', config], { cwd: join(HERE, '../..'), stdio: ['pipe', 'pipe', 'inherit'] });
	const closed = new Promise((resolve) => room.once('close', resolve));
	const lines = createInterface({ input: room.stdout })[Symbol.asyncIterator]();
	const read = async () => {
		const { value, done } = await lines.next();
		if (done) throw Error('the echo room exited');
		return JSON.parse(value);
	};
	const { server } = await read();
	return {
		// Nix's Chromium links only ALSA, so point its loader at libpulse.
		env: { PULSE_SERVER: server, LD_LIBRARY_PATH: process.env.BENCH_PULSE_LIB },
		command(name) {
			room.stdin.write(name + '\n');
			return read();
		},
		async close() {
			room.stdin.end();
			await closed;
		},
	};
}

// Open the module at `page` in its own Chromium, after the classic script `sdk` if it needs one.
// `files` maps the names it may fetch to paths, and `uploads` the names it may post to handlers.
// With an `endpoint`, any WebSocket or a WebTransport dial to another host fails the run.
export async function open({ role, page: script, sdk, files = {}, uploads = {}, endpoint, transport = "webtransport", room, flags = [] }) {
	const failure = Promise.withResolvers();
	failure.promise.catch(() => {});
	const fail = failure.reject;
	const root = `/${randomUUID()}/`;
	const served = {
		...Object.fromEntries(['media.mjs', 'worker.mjs', 'voice-track.mjs', 'audio.mjs', 'speaker.mjs', 'tap.mjs', 'webrtc-stats.mjs'].map((name) => [name, join(HERE, name)])),
		'page.js': script, ...(sdk && { 'sdk.js': sdk }), ...files,
	};
	const server = createServer(async (request, response) => {
		try {
			const name = request.url.startsWith(root) ? request.url.slice(root.length) : undefined;
			if (request.method === 'GET') {
				if (name === '') return response.setHeader('Content-Type', 'text/html').end('<!doctype html><link rel="icon" href="data:,"><body></body>');
				if (name === 'clock') return response.end(String(monotonic()));
				if (Object.hasOwn(served, name)) {
					if (/\.m?js$/.test(name)) response.setHeader('Content-Type', 'text/javascript');
					return await pipeline(createReadStream(served[name]), response);
				}
			} else if (Object.hasOwn(uploads, name)) {
				await uploads[name](request);
				return response.end();
			}
			response.writeHead(404).end();
		} catch (error) {
			fail(error);
			response.destroy();
		}
	});
	server.listen(Number(process.env.BENCH_PAGE_PORT ?? 0), '127.0.0.1');
	await once(server, 'listening');
	let browser;
	const close = async () => {
		try {
			await browser?.close();
		} finally {
			server.close();
		}
	};
	try {
		browser = await chromium.launch({
			channel: 'chromium',
			env: { ...process.env, ...ISOLATED, ...room?.env },
			args: [...FLAGS, ...(room ? [] : ['--use-fake-device-for-media-stream']), ...flags],
			ignoreDefaultArgs: ['--mute-audio'],
		});
		const context = await browser.newContext();
		// Chromium asks its user before a page dials a private address. Without a device permission it
		// also hides host candidates behind mDNS names, and rounds the speaker delay to 8 ms.
		await context.grantPermissions(['local-network-access', 'microphone', 'camera']);
		const page = await context.newPage();
		page.on('pageerror', fail);
		page.on('crash', () => fail(Error('page crashed')));
		page.on('console', (message) => {
			if (['warning', 'error'].includes(message.type()))
				console.error(role, Math.round(monotonic()), message.text().replace(/access_token=[^&\s]+/g, 'redacted'));
		});
		const pageOrigin = `http://127.0.0.1:${server.address().port}`;
		const dials = endpoint && (await watchDials(context, page, endpoint, transport, pageOrigin, fail));
		await page.goto(`http://127.0.0.1:${server.address().port}${root}`);
		if (sdk) await page.addScriptTag({ url: 'sdk.js' });
		await page.addScriptTag({ url: 'page.js', type: 'module' });
		return {
			page, close, fail, dials,
			version: browser.version(),
			// Await work beside the page, and stop at the first failure on either side.
			race: (...work) => Promise.race([failure.promise, ...work]),
			call: (name, argument) => Promise.race([failure.promise, page.evaluate(([name, argument]) => globalThis[name](argument), [name, argument])]),
		};
	} catch (error) {
		await close();
		throw error;
	}
}

// Record every WebTransport session the page dials, and whether it was established.
async function watchDials(context, page, endpoint, transport, pageOrigin, fail) {
	const cdp = await context.newCDPSession(page);
	// Keep uploaded media out of DevTools' network events.
	await cdp.send('Network.enable', { maxPostDataSize: 1 });
	const established = new Map();
	const dials = { remote: undefined, established: () => [...established.values()] };
	const checkEndpoint = (url) => {
		const remote = new URL(url).host;
		if (remote !== endpoint) fail(Error(`${transport === "webtransport" ? "unexpected transport" : "unexpected dial"} ${url}`));
		return remote;
	};
	cdp.on('Network.webTransportCreated', ({ transportId, url }) => {
		if (transport !== "webtransport") fail(Error(`unexpected WebTransport ${url}`));
		dials.remote = checkEndpoint(url);
		established.set(transportId, false);
	});
	cdp.on('Network.webTransportConnectionEstablished', ({ transportId }) => established.set(transportId, true));
	cdp.on('Network.webSocketCreated', ({ requestId, url }) => {
		if (transport !== "websocket-tcp") fail(Error(`WebSocket fallback to ${url}`));
		dials.remote = checkEndpoint(url);
		established.set(requestId, false);
	});
	cdp.on('Network.webSocketHandshakeResponseReceived', ({ requestId }) => established.set(requestId, true));
	cdp.on('Network.requestWillBeSent', ({ request }) => {
		const url = new URL(request.url);
		if (!["hls-tcp", "ll-hls-tcp"].includes(transport)
			|| !["http:", "https:"].includes(url.protocol)
			|| url.origin === pageOrigin) return;
		if (url.host !== endpoint) fail(Error(`unexpected HLS request ${request.url}`));
		dials.remote = url.host;
	});
	return dials;
}

// Place a page's performance clock on CLOCK_MONOTONIC. Both tick together, so keep the tightest reading.
export async function calibrate(page) {
	const { rtt, offset } = await page.evaluate(async () => (await import('./media.mjs')).clockSample());
	return { rtt, offset, toHost: (ms) => ms + offset, toPage: (ms) => ms - offset };
}

// Run one A/V role for browser.py: its config on stdin, the captured frames on stdout, and what `run`
// returns in the result file. `describe` turns the config into open()'s options.
export async function drive(describe, run) {
	const config = JSON.parse(readFileSync(0, 'utf8'));
	const file = (name) => join(config.control_dir, name);
	const signal = (name, value) => publish(file(name), value);
	const signaled = (name) => published(file(name));
	const session = await open({
		role: config.role,
		transport: config.transport,
		...describe(config),
		files: config.sending ? { video: config.input_video, pcm: config.input_pcm } : {},
		uploads: config.sending ? {} : { pcm: (request) => pipeline(request, createWriteStream(config.output_pcm)), frame },
	});
	try {
		await session.page.exposeFunction('signal', signal);
		await session.page.exposeFunction('signaled', signaled);
		const result = await session.race(run({ ...session, config, signal, signaled }));
		publish(config.result, { ...result, chromium: session.version });
	} finally {
		await session.close();
	}
}

// Resolve the current route, including after the caller changes address.
export const interfaceOf = (ip) =>
	Object.entries(networkInterfaces()).find(([, addresses]) => addresses.some((a) => a.address === ip))?.[0];

export async function emitEvent(path, event, monotonic_ms) {
	// The room can announce the caller's scheduled interruption in advance.
	const remaining = monotonic_ms - monotonic();
	if (remaining > 0) await sleep(remaining);
	appendFileSync(path, JSON.stringify({ event, monotonic_ms }) + '\n');
}

// Both WebRTC Voice rows return the capture clock in host milliseconds.
// In AEC the room owns downlink.wav and its clock, so never accept a page upload.
export async function driveVoice(configPath, describe, run) {
	const config = JSON.parse(readFileSync(configPath, 'utf8'));
	const caller = config.role === 'caller';
	const clip = config.input_audio;
	const wav = join(config.output_dir, caller ? 'downlink.wav' : 'audio.wav');
	const timestamps = join(config.output_dir, caller ? 'downlink_timestamps.json' : 'timestamps.json');
	const emit = (event, time) => emitEvent(config.events_out, event, time);
	await using resources = new AsyncDisposableStack();
	const room = config.impulse && (await openRoom(configPath));
	if (room) resources.defer(room.close);
	const { control = true, ...browser } = describe(config);
	const session = await open({
		role: config.role, ...browser, files: { clip }, room,
		uploads: room ? {} : { capture: async (request) => writeWav(wav, Buffer.concat(await request.toArray())) },
	});
	resources.defer(session.close);
	const file = (name) => join(config.control_dir, name);
	const signal = async (name, value) => {
		const interrupted = name === 'turn' && room?.command('interrupt');
		publish(file(name), value);
		if (['utterance', 'reply'].includes(name)) await emit(name === 'utterance' ? 'utterance_started' : 'first_audio', value.origin_ms);
		if (interrupted) await signal('utterance', { origin_ms: (await interrupted).origin });
	};
	const signaled = (name) => published(file(name));
	let roomCapture;
	let timestampsPublished = false;
	const saveTimestamps = (value) => {
		if (timestampsPublished) throw Error('voice timestamps already published');
		publish(timestamps, value);
		timestampsPublished = true;
	};
	const stopRoom = async () => {
		roomCapture = await room.command('stop');
	};
	if (control) {
		await session.page.exposeFunction('signal', signal);
		await session.page.exposeFunction('signaled', signaled);
	}
	if (room) await session.page.exposeFunction('stopRoom', stopRoom);
	const { rtt, offset } = await session.race(calibrate(session.page));
	const { origin_ms, audio } = await session.race(run({ ...session, config, caller, clip, wav, room, emit, rtt, offset, signal, signaled, saveTimestamps }));
	if (!timestampsPublished) saveTimestamps({ origin_ms, audio: room ? roomCapture.audio : audio });
}

// Frame stdout for the Python writer. The worker awaits each acknowledgement, so nothing piles up.
async function frame(request) {
	const length = Buffer.alloc(4);
	length.writeUInt32LE(Number(request.headers['content-length']));
	process.stdout.write(length);
	for await (const chunk of request) if (!process.stdout.write(chunk)) await once(process.stdout, 'drain');
}
