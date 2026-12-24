import assert from 'node:assert/strict';
import test from 'node:test';
import { recording } from './audio.mjs';

test('empty playout has no timestamp', () => {
	assert.deepEqual(recording([], 1), { pcm: new Int16Array(), audio: [] });
});

const near = (actual, expected) => {
	assert.deepEqual(actual.map(({ sample }) => sample), expected.map(([sample]) => sample));
	for (const [i, { capture_ms }] of actual.entries())
		assert.ok(Math.abs(capture_ms - expected[i][1]) < 1e-6, capture_ms + ' is not ' + expected[i][1]);
};

test('keep silence and repeats, trim pre-roll and preserve gaps without callback jitter', () => {
	const block = (time, timestamp, value) => ({ time, timestamp, pcm: new Int16Array(480).fill(value) });
	const { pcm, audio } = recording(
		[
			block(90, 0, 1),
			block(100, 10000, 0),
			block(110.1, 20100, -5),
			block(120.2, 29900, -5),
			block(140, 50000, 11),
		],
		100,
	);
	near(audio, [[0, 100], [1440, 140.1]]);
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
	// The second read bounds both, since neither block was read before it existed.
	assert.deepEqual(audio, [
		{ sample: 0, capture_ms: 100 },
		{ sample: 480, capture_ms: 120 },
	]);
});

// One block per 10 ms from 1000 ms on. Chromium stamps those queued before the
// stream reached its worker on another clock.
function playing({ queued, read }) {
	return Array.from({ length: 300 }, (_, i) => ({
		time: read(1000 + i * 10, i),
		timestamp: i * 10000 + (i < queued ? 17e6 : 0),
		pcm: new Int16Array(480).fill(i),
	}));
}

const attached = {
	// Measured in Chromium 156 on a WebRTC track that was already playing.
	'filling a device that just opened': playing({ queued: 2, read: (due, i) => [1014.5, 1015.4][i] ?? due }),
	'a backlog of half a second': playing({ queued: 50, read: (due, i) => Math.max(due, 1504 + i / 2) }),
	'one late first read': playing({ queued: 0, read: (due, i) => due + (i ? 0 : 7) }),
	'a clean start': playing({ queued: 0, read: (due) => due }),
};

for (const [name, blocks] of Object.entries(attached)) {
	test(`${name} keeps the steady clock`, () => near(recording(blocks, 0).audio, [[0, 1000]]));

	test(`${name} hides no later gap`, () => {
		for (const lost of [1, 30]) {
			const { audio, pcm } = recording(blocks.filter((_, i) => i < 60 || i >= 60 + lost), 0);
			near(audio, [[0, 1000], [60 * 480, 1600 + lost * 10]]);
			assert.equal(pcm.length, (300 - lost) * 480);
		}
	});
}

test('a stall across the origin cannot place silence before it', () => {
	const blocks = attached['a clean start'].map((b, i) => (i >= 20 && i < 25 ? { ...b, time: 1251 } : b));
	const { audio, pcm } = recording(blocks, 1242);
	// Sample 96 of block 24 plays exactly at the origin.
	near(audio, [[0, 1242]]);
	assert.equal(pcm.length, 276 * 480 - 96);
	assert.deepEqual([pcm[383], pcm[384]], [24, 25]);
	assert.deepEqual(recording(blocks, 1e6), { audio: [], pcm: new Int16Array() });
});

test('a late callback is not a gap', () => {
	const blocks = attached['a clean start'].map((b, i) =>
		i === 40 ? { ...b, time: b.time + 8, timestamp: b.timestamp + 8000 } : b);
	near(recording(blocks, 0).audio, [[0, 1000]]);
});

// PulseAudio's period does not divide into 10 ms blocks. End on its earliest
// phase, since no later block bounds the last few.
const uneven = attached['a clean start'].map((b, i) => {
	const jitter = [-4, 0, 4, 8, -8][i % 5];
	return { ...b, time: b.time + jitter, timestamp: b.timestamp + jitter * 1000 };
});

test('a device that pulls unevenly keeps its typical schedule', () => near(recording(uneven, 0).audio, [[0, 1000]]));

test('late blocks before a gap cannot hide it or move what follows', () => {
	const late = attached['a clean start'].map((b, i) => {
		const ms = { 98: 4, 99: 8 }[i] ?? 0;
		return { ...b, time: b.time + ms, timestamp: b.timestamp + ms * 1000 };
	});
	for (const [blocks, lost] of [[late, 1], [uneven, 2]]) {
		const { audio } = recording(blocks.filter((_, i) => i < 100 || i >= 100 + lost), 0);
		assert.equal(audio.length, 2);
		assert.equal(audio[0].capture_ms, 1000);
		assert.equal(audio[1].capture_ms - audio[1].sample / 48, 1000 + lost * 10);
		// The late blocks themselves are ambiguous, so the cut may include them.
		assert.ok(audio[1].sample > 95 * 480 && audio[1].sample <= 100 * 480);
	}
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
		self.onmessage({ data: { job: 'receive' } });
		await ready;
		self.onmessage({ data: { command: 'attach', kind: 'video', stream: video } });
		self.onmessage({ data: { command: 'attach', kind: 'audio', stream: new ReadableStream() } });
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

test('samples count at the rate the track runs at', () => {
	// 441 samples last 10 ms at 44.1 kHz. One of them is lost.
	const blocks = Array.from({ length: 100 }, (_, i) => ({ time: 1000 + i * 10, timestamp: i * 10000, pcm: new Int16Array(441) }));
	near(recording(blocks.filter((_, i) => i !== 50), 1005, 44100).audio, [[0, 1000 + 221 / 44.1], [50 * 441 - 221, 1510]]);
});
