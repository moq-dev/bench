import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { capture, monotonic, source } from './media.mjs';

const saved = {};
let clock;
let workers = 0;
let replies;

// Run the real worker module on this thread, under a clock that only timers advance.
beforeEach(() => {
	clock = 0;
	const stubs = {
		self: globalThis,
		close() {},
		fetch: async (path) => replies(path),
		setTimeout(callback, ms) {
			const at = clock + ms;
			setImmediate(() => {
				clock = Math.max(clock, at);
				callback();
			});
		},
		Worker: class {
			constructor() {
				globalThis.postMessage = (data) => this.onmessage({ data });
				import('./worker.mjs?' + workers++).then(() => (this.loaded = true));
			}
			async postMessage(data) {
				while (!this.loaded) await new Promise(setImmediate);
				globalThis.onmessage({ data });
			}
		},
		MediaStream: class {},
		Audio: class {
			async play() {}
			pause() {}
		},
	};
	for (const [name, value] of Object.entries(stubs)) {
		saved[name] = globalThis[name];
		globalThis[name] = value;
	}
	saved.now = performance.now;
	performance.now = () => clock;
});

afterEach(() => {
	performance.now = saved.now;
	delete saved.now;
	Object.assign(globalThis, saved);
});

function clip(seconds) {
	const encoder = new TextEncoder();
	const frame = new Uint8Array(6 + 1280 * 720 * 1.5);
	frame.set(encoder.encode('FRAME\n'));
	let left = 30 * seconds;
	const body = new ReadableStream({
		type: 'bytes',
		start: (controller) =>
			controller.enqueue(encoder.encode('YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n')),
		pull(controller) {
			if (left--) return controller.enqueue(frame.slice());
			controller.close();
			controller.byobRequest?.respond(0);
		},
	});
	return (path) =>
		path === 'pcm'
			? { ok: true, arrayBuffer: async () => new ArrayBuffer(2 * 48000 * seconds) }
			: { ok: true, body };
}

function generators(write) {
	globalThis.MediaStreamTrackGenerator = class {
		constructor({ kind }) {
			this.writable = new WritableStream({ write: (frame) => write(kind, frame) });
		}
	};
	globalThis.VideoFrame = globalThis.AudioData = class {
		constructor(data, { timestamp } = data) {
			this.timestamp = timestamp;
		}
		close() {}
	};
}

// A late origin deadlocks here, so bound the wait.
test('the origin is published before the first frame completes', { timeout: 5000 }, async () => {
	const release = Promise.withResolvers();
	const written = { video: [], audio: [] };
	generators((kind, { timestamp }) => {
		written[kind].push(timestamp);
		return release.promise;
	});
	replies = clip(1);
	const input = await source();
	clock = 1234;
	// Both writers block on their first block until the origin has arrived.
	const { origin, finished } = await input.play();
	assert.equal(origin, performance.timeOrigin + 1234);
	assert.ok(written.video.length <= 1 && written.audio.length <= 1);
	release.resolve();
	await finished;
	assert.deepEqual([written.video.length, written.audio.length], [30, 100]);
	assert.deepEqual([written.video[0], written.audio[0]], [1234000, 1234000]);
});

test('a playback failure rejects finished, not the origin', async () => {
	generators((kind) => {
		if (kind === 'audio') throw Error('sink failed');
	});
	replies = clip(1);
	const input = await source();
	const { finished } = await input.play();
	await assert.rejects(finished, /sink failed/);
});

test('the tightest clock reading sets the offset', async () => {
	let call = 0;
	replies = () => {
		// Only the third reading is symmetric and fast.
		const [there, back] = call++ === 2 ? [1, 1] : [8, 0];
		clock += there;
		const host = 5000 + clock;
		clock += back;
		return { ok: true, text: async () => String(host) };
	};
	assert.ok(Math.abs((await monotonic()) - (5000 - performance.timeOrigin)) < 0.01);
	replies = () => {
		clock += 11;
		return { ok: true, text: async () => '5000' };
	};
	await assert.rejects(monotonic(), /host clock/);
});

test('capture returns every time on the host clock with the exact origin', async () => {
	const frames = {
		video: {
			visibleRect: { width: 1280, height: 720 },
			format: 'I420',
			allocationSize: () => 0,
			async copyTo() {},
			close() {},
		},
		audio: { sampleRate: 48000, numberOfChannels: 1, numberOfFrames: 480, timestamp: 0, copyTo() {}, close() {} },
	};
	globalThis.MediaStreamTrackProcessor = class {
		constructor({ track }) {
			this.readable = new ReadableStream({ start: (controller) => controller.enqueue(frames[track.kind]) });
		}
	};
	const uploads = [];
	replies = (path) => uploads.push(path) && { ok: true };
	clock = 70;
	const tracks = [{ kind: 'video' }, { kind: 'audio' }];
	const output = await capture({ getTracks: () => tracks, getAudioTracks: () => tracks.slice(1) });
	while (!uploads.includes('frame')) await new Promise(setImmediate);
	const offset = 20000 - performance.timeOrigin;
	const result = await output.stop(20000.1, offset);
	assert.equal(result.origin_ms, 20000.1);
	assert.deepEqual([result.video.length, result.audio.length], [1, 1]);
	for (const { capture_ms } of [...result.video, ...result.audio]) assert.ok(Math.abs(capture_ms - 20070) < 0.01);
});
