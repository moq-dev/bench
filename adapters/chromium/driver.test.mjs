import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { calibrate, driveVoice, monotonic, open, publish, published, writeWav } from './driver.mjs';
import { mintToken, startLiveKit } from './livekit.mjs';

const work = mkdtempSync(join(tmpdir(), 'driver-'));
test.after(() => rmSync(work, { recursive: true }));
const file = (name, text) => {
	writeFileSync(join(work, name), text);
	return join(work, name);
};

// Open a page whose module is this source.
async function start(t, source, options) {
	const session = await open({ role: 'test', page: file('page.js', source), ...options });
	t.after(session.close);
	return session;
}

test('a page imports the shared modules, fetches its files and uploads its capture', { timeout: 60_000 }, async (t) => {
	let posted;
	const { call, version } = await start(t, `
		import { encodedBytes } from './webrtc-stats.mjs';
		globalThis.run = async (suffix) => {
			if (!encodedBytes || Sdk !== 1) throw Error('missing module');
			const clip = await (await fetch('clip')).text();
			await fetch('capture', { method: 'POST', body: clip + suffix });
			return (await fetch('missing')).status;
		};`, {
		sdk: file('sdk.js', 'var Sdk = 1;'), files: { clip: file('clip', 'sound') },
		uploads: { capture: async (request) => (posted = Buffer.concat(await request.toArray()).toString()) },
	});
	assert.equal(await call('run', '!'), 404);
	assert.equal(posted, 'sound!');
	assert.match(version, /^\d+\./);
});

test('a page error or a failed upload ends the call', { timeout: 60_000 }, async (t) => {
	const source = `globalThis.run = () => { setTimeout(() => { throw Error('late') }); return new Promise(() => {}); };
		globalThis.upload = () => fetch('capture', { method: 'POST', body: 'x' }).then(() => new Promise(() => {}), () => new Promise(() => {}));`;
	await assert.rejects((await start(t, source)).call('run'), /late/);
	const uploads = { capture: () => Promise.reject(Error('disk full')) };
	await assert.rejects((await start(t, source, { uploads })).call('upload'), /disk full/);
});

test('a page tied to an endpoint cannot leave it', { timeout: 60_000 }, async (t) => {
	const source = `globalThis.socket = () => { new WebSocket('ws://127.0.0.1:9/'); return new Promise(() => {}); };
		globalThis.stray = () => { new WebTransport('https://127.0.0.1:10/').ready.catch(() => {}); return new Promise(() => {}); };`;
	const endpoint = '127.0.0.1:9';
	await assert.rejects((await start(t, source, { endpoint })).call('socket'), /WebSocket fallback/);
	await assert.rejects((await start(t, source, { endpoint })).call('stray'), /unexpected transport/);
});

test('transport-aware dial guards reject fallback and accept the selected TCP arm', { timeout: 60_000 }, async (t) => {
	const endpoint = '127.0.0.1:9';
	const ws = `globalThis.run = () => { new WebTransport('https://${endpoint}/').ready.catch(() => {}); return new Promise(() => {}); };`;
	await assert.rejects((await start(t, ws, { endpoint, transport: 'websocket-tcp' })).call('run'), /unexpected WebTransport/);
	const hls = `globalThis.run = () => { fetch('http://${endpoint}/playlist.m3u8'); return new Promise(() => {}); };`;
	const session = await start(t, hls, { endpoint, transport: 'hls-tcp' });
	await assert.rejects(session.call('run'), /Failed to fetch/);
});

test('HLS watching rejects every off-endpoint HTTP request', { timeout: 60_000 }, async (t) => {
	const endpoint = '127.0.0.1:9';
	const session = await start(t, `globalThis.run = () => {
		fetch('http://127.0.0.1:10/playlist.m3u8').catch(() => {});
		return new Promise(() => {});
	};`, { endpoint, transport: 'hls-tcp' });
	await assert.rejects(session.call('run'), /unexpected HLS request/);
});

test('HLS watching ignores non-network data and blob URLs', { timeout: 60_000 }, async (t) => {
	const session = await start(t, `globalThis.run = async () => {
		const script = URL.createObjectURL(new Blob(['export default 1'], { type: 'text/javascript' }));
		await import(script);
		await fetch('data:text/plain,local');
		return 'ok';
	};`, { endpoint: '127.0.0.1:9', transport: 'hls-tcp' });
	assert.equal(await session.call('run'), 'ok');
});

test("the page's clock lands on the host's", { timeout: 60_000 }, async (t) => {
	const { page, call } = await start(t, 'globalThis.now = () => performance.now();');
	const { rtt, toHost, toPage } = await calibrate(page);
	const before = monotonic();
	const now = toHost(await call('now'));
	const after = monotonic();
	assert.ok(now >= before - rtt && now <= after + rtt, `${before} ${now} ${after}`);
	assert.ok(Math.abs(toHost(toPage(before)) - before) < 1e-6);
});

test('a role reads what the other publishes, before or after it asks', async () => {
	const path = join(work, 'offer');
	const waiting = published(path);
	publish(path, { sdp: 'x' });
	assert.deepEqual(await waiting, { sdp: 'x' });
	assert.deepEqual(await published(path), { sdp: 'x' });
	publish(join(work, 'sent'));
	assert.deepEqual(await published(join(work, 'sent')), {});
});

test('a capture is mono 48 kHz PCM16', () => {
	const path = join(work, 'capture.wav');
	writeWav(path, Buffer.alloc(960));
	const wav = readFileSync(path);
	assert.deepEqual([wav.length, wav.readUInt16LE(22), wav.readUInt32LE(24), wav.readUInt32LE(40)], [1004, 1, 48000, 960]);
});

test('LiveKit tokens contain the benchmark grants and verify with HS256', async () => {
	const token = mintToken('secret', 'caller', { roomJoin: true, canPublish: true });
	const [header, body, signature] = token.split('.');
	assert.deepEqual(JSON.parse(Buffer.from(header, 'base64url')), { alg: 'HS256', typ: 'JWT' });
	const { exp, ...claims } = JSON.parse(Buffer.from(body, 'base64url'));
	assert.deepEqual(claims, { iss: 'bench', sub: 'caller', video: { room: 'bench', roomJoin: true, canPublish: true } });
	assert.ok(exp > Date.now() / 1000);
	const key = await crypto.subtle.importKey('raw', Buffer.from('secret'), { name: 'HMAC', hash: 'SHA-256' }, false, ['verify']);
	assert.ok(await crypto.subtle.verify('HMAC', key, Buffer.from(signature, 'base64url'), Buffer.from(header + '.' + body)));
});

test('LiveKit startup rejects a child that exits before readiness', { timeout: 60_000 }, async () => {
	await using resources = new AsyncDisposableStack();
	const launch = (command) => startLiveKit({ resources, ip: '127.0.0.1', voice: true, command });
	await assert.rejects(launch('false'), /livekit-server exited/);
	await assert.rejects(launch(join(work, 'missing')), { code: 'ENOENT' });
});

test('driveVoice emits event anchors and propagates page failures', { timeout: 60_000 }, async () => {
	const configPath = file('voice.json', JSON.stringify({
		role: 'caller', input_audio: file('uplink.wav', ''),
		output_dir: work, control_dir: work, events_out: file('events.jsonl', ''),
	}));
	const script = file('voice-page.mjs', "globalThis.boom = () => reportError(Error('voice page failed'))");
	const origin_ms = monotonic();
	await assert.rejects(driveVoice(configPath, () => ({ page: script }), async ({ page, signal, saveTimestamps }) => {
		await signal('utterance', { origin_ms });
		const timestamps = { origin_ms, audio: [] };
		saveTimestamps(timestamps);
		assert.deepEqual(JSON.parse(readFileSync(join(work, 'downlink_timestamps.json'))), timestamps);
		await page.evaluate(() => boom());
		return new Promise(() => {});
	}), /voice page failed/);
	assert.deepEqual(JSON.parse(readFileSync(join(work, 'events.jsonl'))), { event: 'utterance_started', monotonic_ms: origin_ms });
});
