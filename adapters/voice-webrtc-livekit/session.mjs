// Run one LiveKit endpoint: the agent also owns the SFU.
import { chromium } from 'playwright-core';
import { spawn } from 'node:child_process';
import { createHmac, randomBytes } from 'node:crypto';
import { createSocket } from 'node:dgram';
import { once } from 'node:events';
import { appendFileSync, createReadStream, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import { networkInterfaces } from 'node:os';
import { createInterface } from 'node:readline';
import { pipeline } from 'node:stream/promises';
import { setTimeout as sleep } from 'node:timers/promises';
import { observations, peerHistory } from './stats.mjs';

const HERE = import.meta.dirname;
const HOST = '127.0.0.1';
// The deepest queue in voice-epoch-1 (cellular-deep) holds 2 s.
const QUEUE_TAIL_MS = 2000;
const monotonic = () => Number(process.hrtime.bigint()) / 1e6;

const config = JSON.parse(readFileSync(process.argv[2]));
// Unix socket paths are limited to 108 bytes, so both roles use relative names.
process.chdir(config.control_dir);

const interfaceOf = (ip) =>
	Object.entries(networkInterfaces()).find(([, addresses]) => addresses.some((a) => a.address === ip))?.[0];

function emit(event, monotonic_ms) {
	appendFileSync(config.events_out, JSON.stringify({ event, monotonic_ms }) + '\n');
}

// Signaling stays off the impaired link: namespaces share the filesystem, so
// a Unix socket joins the caller's loopback to the SFU's.
async function relay(listen, connect) {
	const server = net.createServer((near) => {
		const far = net.connect(connect);
		pipeline(near, far, near).catch(() => {});
	});
	server.listen(listen);
	await once(server, 'listening');
	return server;
}

function token(key, identity) {
	const encode = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
	const claims = { iss: 'bench', sub: identity, exp: Math.floor(Date.now() / 1000) + 300, video: { roomJoin: true, room: 'bench' } };
	const body = encode({ alg: 'HS256', typ: 'JWT' }) + '.' + encode(claims);
	return body + '.' + createHmac('sha256', key).update(body).digest('base64url');
}

async function freePort(open) {
	const socket = open();
	await once(socket, 'listening');
	const { port } = socket.address();
	socket.close();
	await once(socket, 'close');
	return port;
}

async function startServer() {
	const key = randomBytes(32).toString('hex');
	const udp = await freePort(() => createSocket('udp4').bind(0, config.bind_ip));
	const port = await freePort(() => net.createServer().listen(0, HOST));
	const settings = {
		port,
		bind_addresses: [HOST],
		keys: { bench: key },
		logging: { json: true, level: 'debug' },
		rtc: { udp_port: udp, tcp_port: 0, use_external_ip: false, ips: { includes: [config.bind_ip + '/32'] } },
	};
	const server = spawn('livekit-server', ['--config-body', JSON.stringify(settings)], { stdio: ['ignore', 'ignore', 'pipe'] });
	const started = Promise.withResolvers();
	const logs = [];
	createInterface({ input: server.stderr }).on('line', (line) => {
		process.stderr.write(line + '\n');
		if (!line.startsWith('{')) return;
		const entry = JSON.parse(line);
		logs.push(entry);
		if (entry.msg === 'starting LiveKit server') started.resolve(entry.version);
	});
	server.on('exit', (code) => started.reject(Error('livekit-server exited: ' + code)));
	return { key, port, udp, logs, version: await started.promise, kill: () => server.kill('SIGKILL') };
}

// Without a device of its own, a page must not reach the host's sound card.
const NO_SOUND_CARD = { ALSA_CONFIG_PATH: '/dev/null', PULSE_SERVER: 'unix:/dev/null' };

async function openPage(speech, capture, env = NO_SOUND_CARD) {
	const files = {
		'/': ['text/html', HERE + '/page.html'],
		'/livekit.js': ['text/javascript', HERE + '/node_modules/livekit-client/dist/livekit-client.umd.js'],
		'/page.mjs': ['text/javascript', HERE + '/page.mjs'],
		'/stats.mjs': ['text/javascript', HERE + '/stats.mjs'],
		'/audio.mjs': ['text/javascript', HERE + '/../chromium/audio.mjs'],
		'/speech': ['audio/wav', speech],
	};
	const server = http.createServer(async (request, response) => {
		if (request.method === 'POST' && request.url === '/capture') {
			const pcm = Buffer.concat(await request.toArray());
			writeFileSync(capture, Buffer.concat([wavHeader(pcm.length), pcm]));
			return response.end();
		}
		const file = files[request.url];
		if (!file) return response.writeHead(404).end();
		response.setHeader('Content-Type', file[0]);
		createReadStream(file[1]).pipe(response);
	});
	server.listen(0, HOST);
	await once(server, 'listening');
	const executablePath = browserPath();
	const browser = await chromium.launch({
		executablePath,
		env: { ...process.env, ...env },
		ignoreDefaultArgs: ['--mute-audio'],
		args: [
			'--disable-gpu',
			'--autoplay-policy=no-user-gesture-required',
			'--use-fake-ui-for-media-stream',
			'--disable-features=WebRtcHideLocalIpsWithMdns',
			'--disable-background-networking',
			'--disable-field-trial-config',
		],
	});
	const page = await browser.newPage();
	// With this permission Chromium reports outputLatency to 3 ms instead of 8. Only a caller has a speaker.
	if (config.role === 'caller') await page.context().grantPermissions(['microphone']);
	page.on('console', (message) => console.error(message.text().replace(/access_token=[^&\s]+/g, 'redacted')));
	const failed = new Promise((_, reject) => page.on('pageerror', reject));
	failed.catch(() => {});
	await page.goto(`http://${HOST}:${server.address().port}/`);
	await page.waitForFunction(() => globalThis.voice);
	// Chromium and Node both read CLOCK_MONOTONIC. Keep the tightest round trip.
	let best = { rtt: Infinity };
	for (let i = 0; i < 20; i++) {
		const before = monotonic();
		const now = await page.evaluate(() => performance.now());
		const after = monotonic();
		if (after - before < best.rtt) best = { rtt: after - before, offset: (before + after) / 2 - now };
	}
	const call = (name, argument) =>
		Promise.race([failed, page.evaluate(([name, argument]) => voice[name](argument), [name, argument])]);
	return {
		call,
		failed,
		version: browser.version(),
		clockError: best.rtt / 2,
		toHost: (ms) => ms + best.offset,
		toPage: (ms) => ms - best.offset,
		async close() {
			await browser.close();
			server.close();
		},
	};
}

// Nix links each browser directory, which rules out globSync.
function browserPath() {
	let path = process.env.PLAYWRIGHT_BROWSERS_PATH;
	for (const pattern of [/^chromium-/, /^chrome-linux/]) path += '/' + readdirSync(path).find((name) => pattern.test(name));
	return path + '/chrome';
}

function wavHeader(length) {
	const header = Buffer.alloc(44);
	header.write('RIFF', 0);
	header.writeUInt32LE(36 + length, 4);
	header.write('WAVEfmt ', 8);
	header.writeUInt32LE(16, 16);
	header.writeUInt16LE(1, 20);
	header.writeUInt16LE(1, 22);
	header.writeUInt32LE(48000, 24);
	header.writeUInt32LE(96000, 28);
	header.writeUInt16LE(2, 32);
	header.writeUInt16LE(16, 34);
	header.write('data', 36);
	header.writeUInt32LE(length, 40);
	return header;
}

async function report(page, name, clock, extra) {
	const { sent_bytes, received_bytes, ...seen } = observations(await page.call('observe'));
	const backend = `chromium ${page.version} libwebrtc ${seen.negotiated_codec}`;
	const mode = config.role === 'agent' ? 'agent' : 'sender';
	writeFileSync(
		config.manifest_out,
		JSON.stringify({
			adapter: config.adapter,
			mode,
			topology: 'sfu',
			encoder_backend: backend,
			decoder_backend: backend,
			media_interface: interfaceOf(seen.hop.local.split(':')[0]),
			clock_error_ms: page.clockError,
			...seen,
			encoded_bytes: mode === 'agent' ? { down: sent_bytes } : { up: sent_bytes, down: received_bytes },
			...extra,
		}),
	);
	writeFileSync(`${config.output_dir}/${name}.json`, JSON.stringify(clock));
	writeFileSync(`${config.output_dir}/${config.role}.metadata.json`, JSON.stringify(config.metadata));
}

async function agent() {
	const server = await startServer();
	const signal = await relay('signal.sock', { host: HOST, port: server.port });
	const page = await openPage(config.downlink, config.output_dir + '/audio.wav');
	const url = `ws://${HOST}:${server.port}`;
	const joined = page.call('join', { url, token: token(server.key, 'agent') });
	const listening = Promise.withResolvers();
	const replied = (async () => {
		await joined;
		await listening.promise;
		const { sent } = await page.call('speak');
		emit('first_audio', page.toHost(sent));
		return (await page.call('spoken')).map(page.toHost);
	})();
	const finished = Promise.withResolvers();
	const routes = {
		'/token': () => token(server.key, 'caller'),
		'/heard': () => page.call('heard'),
		'/route': () => peerHistory(server.logs).at(-1).split(':')[0],
		'/reply': () => listening.resolve(),
		'/drain': async () => {
			const [began] = await replied;
			await sleep(QUEUE_TAIL_MS + config.max_latency_ms);
			return began;
		},
		'/finish': async (origin) => {
			const audio = (await page.call('record', page.toPage(origin))).map((b) => ({ ...b, capture_ms: page.toHost(b.capture_ms) }));
			const handoffs = await replied;
			// Reply latency counts from the first synthesized chunk.
			config.metadata.burst_origin_ms = handoffs[0];
			await report(page, 'timestamps', { origin_ms: origin, audio }, {
				local: `${config.bind_ip}:${server.udp}`,
				peer_history: peerHistory(server.logs),
				tts_handoff_ms: handoffs,
				versions: { livekit: server.version, chromium: page.version },
			});
		},
	};
	const control = http.createServer(async (request, response) => {
		try {
			const body = Buffer.concat(await request.toArray()).toString();
			response.end(JSON.stringify((await routes[request.url](JSON.parse(body))) ?? null));
			if (request.url === '/finish') response.on('close', finished.resolve);
		} catch (error) {
			finished.reject(error);
			response.writeHead(500).end();
		}
	});
	control.listen('control.sock');
	await once(control, 'listening');
	process.stdout.write(JSON.stringify({ ready: `${config.bind_ip}:${server.udp}` }) + '\n');
	await Promise.race([finished.promise, page.failed, Promise.all([joined, replied]).then(() => finished.promise)]);
	await page.close();
	control.close();
	signal.close();
	server.kill();
}

async function post(path, value = null) {
	const request = http.request({ socketPath: 'control.sock', path, method: 'POST' });
	request.end(JSON.stringify(value));
	const [response] = await once(request, 'response');
	const body = Buffer.concat(await response.toArray()).toString();
	if (response.statusCode !== 200) throw Error(path + ' failed');
	return JSON.parse(body);
}

// The AEC scenario replaces the synthetic track with a real audio device.
async function openDevice() {
	const device = spawn('python3', ['-m', 'adapters.voice-webrtc-livekit.device', process.argv[2]], {
		cwd: HERE + '/../..',
		stdio: ['pipe', 'pipe', 'inherit'],
	});
	const lines = createInterface({ input: device.stdout })[Symbol.asyncIterator]();
	const read = async () => {
		const { value, done } = await lines.next();
		if (done) throw Error('audio device exited');
		return JSON.parse(value);
	};
	return {
		...(await read()),
		command(name) {
			device.stdin.write(name + '\n');
			return read();
		},
	};
}

async function caller() {
	const signal = await relay({ host: HOST, port: 0 }, { path: 'signal.sock' });
	const device = config.impulse && (await openDevice());
	// Nix's Chromium links only ALSA, so point its loader at libpulse.
	const env = device ? { PULSE_SERVER: device.server, LD_LIBRARY_PATH: process.env.BENCH_PULSE_LIB } : undefined;
	const page = await openPage(config.uplink, config.output_dir + '/downlink.wav', env);
	const url = `ws://${HOST}:${signal.address().port}`;
	const options = { url, token: await post('/token'), device: Boolean(device), speaker: !device };
	const speak = async () => page.toHost((await page.call('speak')).origin);
	let origin;
	let connect_ms;
	if (config.scenario_kind === 'cold-connect') {
		// The caller is already talking when it dials.
		[origin, connect_ms] = await Promise.all([speak(), page.call('join', options)]);
	} else {
		connect_ms = await page.call('join', options);
		// The caller speaks once both microphones reach the other side.
		await Promise.all([page.call('heard'), post('/heard')]);
	}
	if (device) {
		// The reply comes first, so that the caller can interrupt it.
		const interrupted = device.command('interrupt');
		await post('/reply');
		({ origin } = await interrupted);
		await sleep(Math.max(0, origin - monotonic()));
	} else {
		origin ??= await speak();
	}
	emit('utterance_started', origin);
	const turn = (readFileSync(config.uplink).length - 44) / 96;
	await sleep(Math.max(0, origin + turn - monotonic()));
	// The agent answers once the turn ends, over whatever address the call recovered on.
	// Chromium can select a pair on the new address that never reaches the SFU, so ask the SFU.
	while (!interfaceOf(await post('/route'))) await sleep(50);
	if (!device) await post('/reply');
	const began = await Promise.race([page.failed, post('/drain')]);
	let audio;
	if (device) {
		({ audio } = await device.command('stop'));
		config.metadata.render_tap = true;
		// The agent must hear the room's last reflection of the recorded speaker.
		await sleep(statSync(config.impulse).size / 192 + config.max_latency_ms);
	} else {
		audio = (await page.call('record', page.toPage(began))).map((b) => ({ ...b, capture_ms: page.toHost(b.capture_ms) }));
	}
	// The agent takes the SFU down once it finishes, so observe the session first.
	await report(page, 'downlink_timestamps', { origin_ms: began, audio }, {
		connect_ms,
		// The room's tap hears its own device, so nothing was added.
		...(device && { presentation: { device: 'room' } }),
		versions: { chromium: page.version },
	});
	await Promise.race([page.failed, post('/finish', origin)]);
	await page.close();
	signal.close();
}

await (config.role === 'agent' ? agent() : caller());
process.exit(0);
