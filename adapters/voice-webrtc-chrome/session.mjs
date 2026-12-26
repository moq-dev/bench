// SDP crosses the impaired link. Only harness events use the control directory.
import { once } from 'node:events';
import http from 'node:http';
import { appendFileSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { calibrate, monotonic, open, openRoom, publish, published, writeWav } from '../chromium/driver.mjs';

const HERE = import.meta.dirname;
const EVENTS = { utterance: 'utterance_started', reply: 'first_audio' };
const [, , path, observed] = process.argv;
const config = JSON.parse(readFileSync(path, 'utf8'));
const caller = config.role === 'caller';
const [clip, peerClip] = caller ? [config.uplink, config.downlink] : [config.downlink, config.uplink];
const wav = join(config.output_dir, caller ? 'downlink.wav' : 'audio.wav');
const durationOf = (path) => (statSync(path).size - 44) / 96;

const room = config.impulse && (await openRoom(path));
let heard;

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

async function offer(description) {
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
			throw error;
		}
	});
	server.listen(Number(description.address.split(':')[1]), config.bind_ip);
	await once(server, 'listening');
	process.stdout.write(JSON.stringify({ ready: description.address }) + '\n');
}

async function exchange(path, description) {
	const request = http.request('http://' + config.impairment_endpoint + path, {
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

async function signal(name, value) {
	const interrupted = name === 'turn' && room?.command('interrupt');
	publish(join(config.control_dir, name), value);
	if (EVENTS[name]) {
		// Record an anchor once the host clock has reached it.
		await sleep(Math.max(0, value.origin_ms - monotonic()));
		appendFileSync(config.events_out, JSON.stringify({ event: EVENTS[name], monotonic_ms: value.origin_ms }) + '\n');
	}
	// The room speaks for the caller, on its own schedule.
	if (interrupted) await signal('utterance', { origin_ms: (await interrupted).origin });
}

const { page, close, call, version } = await open({
	role: config.role,
	page: join(HERE, 'peer.js'),
	files: { 'track.mjs': join(HERE, 'track.mjs'), clip },
	uploads: { capture: async (request) => writeWav(wav, Buffer.concat(await request.toArray())) },
	room,
});
try {
	await page.exposeFunction('signal', signal);
	await page.exposeFunction('signaled', (name) => published(join(config.control_dir, name),
		name === 'restart-offer' && join(config.control_dir, 'finish')));
	if (caller) {
		await page.exposeFunction('exchange', exchange);
	} else {
		await page.exposeFunction('offer', offer);
		await page.exposeFunction('answer', () => answer.promise);
		await page.exposeFunction('restartOffer', () => Promise.race([
			restart.promise,
			published(join(config.control_dir, 'finish')).then(() => null),
		]));
		await page.exposeFunction('restartAnswer', restarted.resolve);
	}
	// The far end as the room heard it, not as the page decoded it.
	await page.exposeFunction('stopRoom', async () => void ({ audio: heard } = await room.command('stop')));
	const { rtt, offset } = await calibrate(page);
	const { origin_ms, audio, ...result } = await call('run', {
		role: config.role, tuned: config.adapter === 'webrtc-chrome-tuned',
		min_latency_ms: config.min_latency_ms, endpoint: config.impairment_endpoint,
		cold: config.call_mode === 'cold-connect', aec: Boolean(room),
		clip_ms: durationOf(clip), peer_clip_ms: durationOf(peerClip), offset,
	});
	writeFileSync(join(config.output_dir, caller ? 'downlink_timestamps.json' : 'timestamps.json'), JSON.stringify({ origin_ms, audio: heard ?? audio }));
	publish(observed, {
		...result, signaling, clock_rtt_ms: rtt, chromium: version,
		...(room && { presentation: { device: 'room' }, room: { gain: config.gain, render_tap_ms: durationOf(wav) } }),
	});
} finally {
	server?.close();
	await close();
	room?.close();
}
