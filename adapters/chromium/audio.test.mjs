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
				for (const [i, [width, height]] of sizes.entries()) {
					controller.enqueue({
						timestamp: i * 33333,
						// Only WebRTC frames carry an RTP timestamp.
						metadata: () => (i ? { rtpTimestamp: 9000 + i } : {}),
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
		assert.deepEqual(shown.map(({ id }) => id), [0, 9001, 9002]);
	} finally {
		globalThis.fetch = fetch;
	}
});
