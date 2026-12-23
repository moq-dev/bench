import assert from 'node:assert/strict';
import test from 'node:test';
import { recording } from './audio.mjs';

test('empty playout has no timestamp', () => {
	assert.deepEqual(recording([], 1), { pcm: new Int16Array(), audio: [] });
});

test('keep silence and repeats, trim pre-roll and preserve gaps without callback jitter', () => {
	const block = (time, timestamp, value) => ({ time, timestamp, pcm: new Int16Array(480).fill(value) });
	const { pcm, audio } = recording(
		[
			block(90, 0, 1),
			block(100, 10000, 0),
			block(110.2, 20100, -5),
			block(119.9, 29900, -5),
			block(139.9, 49900, 11),
		],
		100,
	);
	assert.deepEqual(audio, [
		{ sample: 0, capture_ms: 100 },
		{ sample: 1440, capture_ms: 139.9 },
	]);
	assert.deepEqual(
		[...pcm],
		[0, -5, -5, 11].flatMap((x) => Array(480).fill(x)),
	);
});

test('a delayed first read cannot hide a lost block or overlap the next segment', () => {
	const pcm = new Int16Array(480);
	const { audio } = recording([
		{ time: 115, timestamp: 0, pcm },
		{ time: 120, timestamp: 20000, pcm },
	], 100);
	assert.deepEqual(audio, [
		{ sample: 0, capture_ms: 115 },
		{ sample: 480, capture_ms: 135 },
	]);
});

test('the receiver logs the native size of every frame', async () => {
	const messages = [];
	const uploads = [];
	const waiting = {};
	globalThis.self = globalThis;
	globalThis.postMessage = (value) => {
		messages.push(value);
		waiting[value === 'ready' ? 'ready' : 'result']?.();
	};
	globalThis.close = () => {};
	const fetch = globalThis.fetch;
	globalThis.fetch = async (path, { body }) => {
		if (path === 'frame') uploads.push([...new Uint16Array(await body.slice(0, 4).arrayBuffer())]);
		return { ok: true };
	};
	try {
		await import('./worker.mjs');
		const sizes = [[320, 180], [640, 360], [1280, 720]];
		const video = new ReadableStream({
			start(controller) {
				for (const [width, height] of sizes) {
					controller.enqueue({
						visibleRect: { width, height },
						format: 'I420',
						allocationSize: () => (width * height * 3) / 2,
						copyTo: async () => {},
						close() {},
					});
				}
			},
		});
		const ready = new Promise((resolve) => (waiting.ready = resolve));
		const result = new Promise((resolve) => (waiting.result = resolve));
		self.onmessage({ data: { job: 'receive', video, audio: new ReadableStream() } });
		await ready;
		while (uploads.length < sizes.length) await new Promise(setImmediate);
		self.onmessage({ data: { command: 'stop', origin: 0 } });
		await result;
		const { video: shown, audio, error } = messages.at(-1);
		assert.equal(error, undefined);
		assert.deepEqual(audio, []);
		assert.deepEqual(shown.map(({ width, height }) => [width, height]), sizes);
		assert.deepEqual(uploads, sizes);
		assert.ok(shown.every(({ capture_ms }, i) => !i || capture_ms > shown[i - 1].capture_ms));
	} finally {
		globalThis.fetch = fetch;
	}
});

test('the sender reports its origin before the clip ends', { timeout: 10_000 }, async () => {
	const messages = [];
	const arrived = [];
	const next = () => new Promise((resolve) => arrived.push(resolve));
	const { postMessage, fetch } = globalThis;
	globalThis.self = globalThis;
	globalThis.close = () => {};
	globalThis.postMessage = (value) => {
		messages.push(value);
		arrived.shift()?.();
	};
	globalThis.VideoFrame = globalThis.AudioData = class {
		close() {}
	};
	const frame = Buffer.concat([Buffer.from('FRAME\n'), Buffer.alloc(1280 * 720 * 1.5)]);
	const clip = Buffer.concat([Buffer.from('YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n'), ...Array(30).fill(frame)]);
	// Node's Blob streams are byte streams, which the worker's BYOB reads need.
	globalThis.fetch = async (path) => (path === 'pcm'
		? new Response(new Uint8Array(96000))
		: { ok: true, body: new Blob([clip]).stream() });
	try {
		// A command replaces the job handler, so take a fresh worker.
		await import('./worker.mjs?send');
		const { promise: held, resolve: release } = Promise.withResolvers();
		const track = () => new WritableStream({ write: () => held });
		let arrival = next();
		self.onmessage({ data: { job: 'send', video: track(), audio: track() } });
		await arrival;
		assert.equal(messages.at(-1), 'ready');
		arrival = next();
		const before = performance.timeOrigin + performance.now();
		self.onmessage({ data: { command: 'play' } });
		await arrival;
		// Neither track has accepted its first write yet.
		assert.ok(messages.at(-1).origin >= before);
		arrival = next();
		release();
		await arrival;
		assert.deepEqual(messages.at(-1), {});
	} finally {
		Object.assign(globalThis, { postMessage, fetch });
	}
});
