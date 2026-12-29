// Run one LiveKit endpoint. The agent also owns the SFU.
import { once } from 'node:events';
import { statSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { driveVoice, interfaceOf, monotonic } from '../chromium/driver.mjs';
import { HOST, PORT, mintToken, startLiveKit } from '../chromium/livekit.mjs';
import { peerHistory } from '../chromium/webrtc-stats.mjs';

// Keep recording for the original 2 s drain allowance after speech ends.
const QUEUE_TAIL_MS = 2000;
const describe = () => ({
	page: join(import.meta.dirname, 'page.mjs'),
	sdk: join(process.env.BENCH_LIVEKIT_CLIENT, 'dist/livekit-client.umd.js'),
	control: false,
});

async function report(page, extra) {
	const { config } = page;
	const { sent_bytes, received_bytes, ...seen } = await page.call('observe');
	const backend = `chromium ${page.version} libwebrtc ${seen.negotiated_codec}`;
	const mode = config.role === 'agent' ? 'agent' : 'sender';
	const detected = seen.states?.find(({ state }) => ['disconnected', 'failed'].includes(state))?.monotonic_ms ?? null;
	writeFileSync(
		config.manifest_out,
		JSON.stringify({
			adapter: config.adapter,
			mode,
			topology: 'sfu',
			encoder_backend: backend,
			opus_mode: null,
			decoder_backend: backend,
			media_interface: config.media_interface ?? interfaceOf(seen.hop.local.split(':')[0]),
			clock_error_ms: page.rtt / 2,
			...seen,
			encoded_bytes: mode === 'agent' ? { down: sent_bytes } : { up: sent_bytes, down: extra.recovered === false ? 0 : received_bytes },
			...extra,
			rebind_detected_ms: detected,
		}),
	);
	writeFileSync(`${config.output_dir}/${config.role}.metadata.json`, JSON.stringify(config.metadata));
}

async function agent(page) {
	const { config, emit, fail, saveTimestamps } = page;
	const server = await startLiveKit({ resources, ip: config.bind_ip, voice: true, fail });
	const token = (identity) => mintToken(server.key, identity, { roomJoin: true });
	const url = `ws://${HOST}:${PORT}`;
	const joined = page.call('join', { url, token: token('agent') });
	const listening = Promise.withResolvers();
	const cancelled = Promise.withResolvers();
	const replied = (async () => {
		await joined;
		if (await Promise.race([listening.promise.then(() => true), cancelled.promise.then(() => false)]) === false) return null;
		const { handoff } = await page.call('speak');
		await emit('first_audio', handoff);
		return page.call('spoken');
	})();
	replied.catch(fail);
	const finished = Promise.withResolvers();
	let timestamps;
	const routes = {
		'/token': () => ({ port: PORT, token: token('caller') }),
		'/heard': () => page.call('heard'),
		'/route': () => peerHistory(server.logs).at(-1).split(':')[0],
		'/reply': () => listening.resolve(),
		'/abort': async (origin) => {
			cancelled.resolve();
			const began = origin.origin_ms;
			timestamps = { origin_ms: began, audio: await page.call('record', { origin_ms: began }) };
			saveTimestamps(timestamps);
			await replied;
			await report(page, {
				local: `${config.bind_ip}:${server.udp}`,
				server_pid: server.pid,
				peer_history: peerHistory(server.logs),
				tts_handoff_ms: [], recovered: false, encoded_bytes: { down: 0 },
				versions: { livekit: server.version, chromium: page.version },
			});
		},
		'/drain': async () => {
			const [began] = await replied;
			await sleep(QUEUE_TAIL_MS + config.max_latency_ms);
			return began;
		},
		'/finish': async (origin) => {
			timestamps = { origin_ms: origin, audio: await page.call('record', origin) };
			saveTimestamps(timestamps);
			const handoffs = await replied;
			// Reply latency counts from the first synthesized chunk.
			config.metadata.burst_origin_ms = handoffs[0];
			await report(page, {
				local: `${config.bind_ip}:${server.udp}`,
				server_pid: server.pid,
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
		if (['/finish', '/abort'].includes(request.url)) response.on('close', finished.resolve);
		} catch (error) {
			fail(error);
			response.writeHead(500).end();
		}
	});
	resources.defer(() => control.close());
	control.listen('control.sock');
	await once(control, 'listening');
	process.stdout.write(JSON.stringify({ ready: `${config.bind_ip}:${server.udp}` }) + '\n');
	await finished.promise;
	return timestamps;
}

async function post(path, value = null) {
	const request = http.request({ socketPath: 'control.sock', path, method: 'POST' });
	request.end(JSON.stringify(value));
	const [response] = await once(request, 'response');
	const body = Buffer.concat(await response.toArray()).toString();
	if (response.statusCode !== 200) throw Error(path + ' failed');
	return JSON.parse(body);
}

async function caller(page) {
	const { config, room, emit } = page;
	const { port, token } = await post('/token');
	const host = config.impairment_endpoint.split(':')[0];
	const options = { url: 'ws://' + host + ':' + port, token, device: Boolean(room), speaker: !room };
	// Count only signaling connections that received a frame, omitting the URL's access token.
	const signaling = [];
	page.page.on('websocket', (socket) => {
		socket.once('framereceived', () => signaling.push({ local: null, remote: new URL(socket.url()).host, monotonic_ms: monotonic() }));
	});
	const speak = async () => (await page.call('speak')).origin;
	let origin;
	let recovered = true;
	let connect_ms;
	if (config.call_mode === 'cold-connect') {
		// The caller is already talking when it dials.
		[origin, connect_ms] = await Promise.all([speak(), page.call('join', options)]);
	} else {
		connect_ms = await page.call('join', options);
		// The caller speaks once both microphones reach the other side.
		await Promise.all([page.call('heard'), post('/heard')]);
	}
	if (room) {
		// The reply comes first, so that the caller can interrupt it.
		const interrupted = room.command('interrupt');
		await post('/reply');
		({ origin } = await interrupted);
	} else {
		origin ??= await speak();
	}
	await emit('utterance_started', origin);
	const turn = (statSync(config.input_audio).size - 44) / 96;
	await sleep(Math.max(0, origin + turn - monotonic()));
	// The agent answers once the turn ends, over whatever address the call recovered on.
	// Chromium can select a pair on the new address that never reaches the SFU, so ask the SFU.
	const deadline = config.epoch >= 4 ? monotonic() + config.recovery_timeout_ms : Infinity;
	while (!interfaceOf(await post('/route'))) {
		if (config.epoch >= 4 && !room && monotonic() >= deadline) {
			recovered = false;
			break;
		}
		await sleep(Math.min(50, Math.max(1, deadline - monotonic())));
	}
	if (!room && !recovered) {
		await post('/abort', { origin_ms: origin });
		const audio = await page.call('record', { origin_ms: origin, empty: true });
		await report(page, { connect_ms, signaling, recovered: false, versions: { chromium: page.version } });
		return { origin_ms: origin, audio };
	}
	if (!room) await post('/reply');
	const began = await post('/drain');
	let audio;
	if (room) {
		await page.call('stopRoom');
		config.metadata.render_tap = true;
		// The agent must hear the room's last reflection of the recorded speaker.
		await sleep(statSync(config.impulse).size / 192 + config.max_latency_ms);
	} else {
		audio = await page.call('record', { origin_ms: began, empty: !recovered });
	}
	// The agent takes the SFU down once it finishes, so observe the session first.
	await report(page, {
		connect_ms, signaling,
		// The room's tap hears its own device, so nothing was added.
		...(room && { presentation: { device: 'room' } }),
		versions: { chromium: page.version },
	});
	await post('/finish', origin);
	return { origin_ms: began, audio };
}

// Close the browsers before taking the SFU down.
await using resources = new AsyncDisposableStack();
await driveVoice(process.argv[2], describe, async (page) => {
	// Unix socket paths are limited to 108 bytes, so both roles use relative names.
	process.chdir(page.config.control_dir);
	page.config.media_interface = interfaceOf(page.config.bind_ip);
	await page.call('prepare', { offset: page.offset, device: Boolean(page.room) });
	return page.caller ? caller(page) : agent(page);
});
