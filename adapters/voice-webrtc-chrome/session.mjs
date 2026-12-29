// SDP crosses the impaired link. Only harness events use the control directory.
import { once } from 'node:events';
import http from 'node:http';
import { statSync } from 'node:fs';
import { join } from 'node:path';
import { driveVoice, monotonic, publish } from '../chromium/driver.mjs';

const HERE = import.meta.dirname;
const [, , path, observed] = process.argv;
const durationOf = (path) => (statSync(path).size - 44) / 96;

// Use the same port for HTTP as the agent's announced UDP candidate.
const signaling = [];
const answer = Promise.withResolvers();
const restart = Promise.withResolvers();
const restarted = Promise.withResolvers();
let server;

function observe(socket) {
	signaling.push({
		local: socket.localAddress + ':' + socket.localPort,
		remote: socket.remoteAddress + ':' + socket.remotePort,
		monotonic_ms: monotonic(),
	});
}

async function offer(description, ip, fail) {
	server = http.createServer(async (request, response) => {
		try {
			const route = request.method + ' ' + request.url;
			if (!['GET /offer', 'POST /answer', 'POST /restart'].includes(route)) return response.writeHead(404).end();
			observe(request.socket);
			if (route === 'GET /offer') return response.end(JSON.stringify(description));
			const remote = JSON.parse(Buffer.concat(await request.toArray()));
			if (route === 'POST /answer') {
				answer.resolve(remote);
				response.end('null');
			} else {
				restart.resolve(remote);
				response.end(JSON.stringify(await restarted.promise));
			}
		} catch (error) {
			response.writeHead(500).end();
			fail(error);
		}
	});
	server.listen(Number(description.address.split(':')[1]), ip);
	await once(server, 'listening');
	process.stdout.write(JSON.stringify({ ready: description.address }) + '\n');
}

async function exchange(endpoint, path, description) {
	const request = http.request('http://' + endpoint + path, {
		method: description ? 'POST' : 'GET',
		// Restart on a fresh socket so the kernel selects the caller's new address.
		agent: path === '/restart' ? false : undefined,
	});
	request.end(JSON.stringify(description));
	const [response] = await once(request, 'response');
	observe(response.socket);
	if (response.statusCode !== 200) throw Error('signaling failed: ' + path);
	return JSON.parse(Buffer.concat(await response.toArray()));
}

const describe = () => ({ page: join(HERE, 'peer.js') });

async function run({ page, call, fail, config, caller, room, clip, wav, rtt, offset, version, signaled }) {
	if (caller) {
		await page.exposeFunction('exchange', (path, sdp) => exchange(config.impairment_endpoint, path, sdp));
	} else {
		await page.exposeFunction('offer', (sdp) => offer(sdp, config.bind_ip, fail));
		await page.exposeFunction('answer', () => answer.promise);
		await page.exposeFunction('restartOffer', () => Promise.race([
			restart.promise,
			signaled('finish').then(() => null),
		]));
		await page.exposeFunction('restartAnswer', restarted.resolve);
	}
	const { origin_ms, audio, ...result } = await call('run', {
		role: config.role, tuned: config.adapter === 'webrtc-chrome-tuned',
		min_latency_ms: config.min_latency_ms, endpoint: config.impairment_endpoint,
		cold: config.call_mode === 'cold-connect', aec: Boolean(room),
		clip_ms: durationOf(clip), peer_clip_ms: durationOf(caller ? config.downlink : config.uplink), offset,
		recovery_timeout_ms: config.recovery_timeout_ms,
	});
	publish(observed, {
		...result, signaling, clock_rtt_ms: rtt, chromium: version,
		...(room && { presentation: { device: 'room' }, room: { gain: config.gain, render_tap_ms: durationOf(wav) } }),
	});
	return { origin_ms, audio, recovered: result.recovered ?? true };
}

try {
	await driveVoice(path, describe, run);
} finally {
	server?.close();
}
