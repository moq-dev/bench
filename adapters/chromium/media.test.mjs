import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { capture, composited, monotonic, presented, scanout, source } from './media.mjs';

const saved = {};
let clock;
let workers = 0;
let running = 0;
let replies;

// Run the real worker module on this thread, under a clock that only timers advance.
beforeEach(() => {
	clock = 0;
	const test = ++running;
	const stubs = {
		self: globalThis,
		close() {},
		fetch: async (path, options) => replies(path, options),
		setTimeout(callback, ms) {
			const at = clock + ms;
			setImmediate(() => {
				// A failed clip leaves its other track playing.
				if (test !== running) return;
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
	return (path, { cache }) => {
		assert.equal(cache, 'no-store', 'the source clip would be written to disk as it plays');
		return path === 'pcm'
			? { ok: true, arrayBuffer: async () => new ArrayBuffer(2 * 48000 * seconds) }
			: { ok: true, body };
	};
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

test('coalesced frames keep one ordered time each, between their neighbors', () => {
	const frame = (id, time, width = 1280) => ({ id, time, width, height: 720 });
	const frames = [
		frame(1, 0, 640), // Coalesced before the first callback.
		frame(2, 33),
		frame(3, 66), // Displayed, but its callback was skipped.
		frame(4, 100),
		// A stall delivers a burst. Only its last frame is displayed.
		frame(5, 500),
		frame(6, 500),
		frame(7, 500),
		frame(8, 533), // Still waiting when capture stops.
	];
	const shown = new Map([[2, 50], [4, 120], [7, 510], [99, 700]]);
	const video = presented(frames, shown);
	assert.deepEqual(video.map(({ width }) => width), frames.map(({ width }) => width));
	const expected = [17, 50, 83, 120, 510, 510.001, 510.002, 543];
	for (const [i, { capture_ms }] of video.entries()) assert.ok(Math.abs(capture_ms - expected[i]) < 1e-6);
	assert.deepEqual(presented([], shown), []);
	assert.throws(() => presented(frames, new Map()), /presented no captured frame/);
});

// Play one frame and one audio block through capture's real worker. Both tracks
// already play before capture starts.
// They are attached at 70 ms.
async function record({ coalesced = 0, rtpTimestamp, timestamp, mediaTime, latency = 0.03, feedback = 0, playing = 16, interval = 16, only, rate = 48000, named }) {
	const close = () => {};
	const frames = {
		video: {
			timestamp,
			metadata: () => ({ rtpTimestamp }),
			visibleRect: { width: 1280, height: 720 },
			format: 'I420',
			allocationSize: () => 0,
			async copyTo() {},
			close,
		},
		audio: { sampleRate: rate, numberOfChannels: 1, numberOfFrames: 480, timestamp: 0, copyTo() {}, close },
	};
	globalThis.MediaStreamTrackProcessor = class {
		constructor({ track }) {
			this.readable = new ReadableStream({ start(controller) {
				controller.enqueue(frames[track.kind]);
				if (track.kind === 'audio') return;
				for (let i = 1; i <= coalesced; ++i) controller.enqueue({ ...frames.video, timestamp: timestamp + i * 33333 });
			} });
		}
	};
	globalThis.AudioContext = class {
		state = 'running';
		outputLatency = latency;
		async close() {}
	};
	let present;
	const screen = { requestVideoFrameCallback: (callback) => (present = callback) };
	globalThis.document = { createElement: () => screen, body: { append() {} } };
	const played = [];
	globalThis.MediaStream = class {
		constructor(tracks) {
			this.tracks = tracks;
		}
	};
	globalThis.Audio = class {
		async play() {
			played.push(this.srcObject.tracks);
		}
		pause() {}
	};
	let refreshes = 0;
	let calls = 0;
	// Some callbacks skip a refresh, and one arrives a millisecond after its predecessor.
	globalThis.requestAnimationFrame = (callback) => {
		if (screen.srcObject) return callback((refreshes += playing));
		refreshes += calls++ === 1 ? 1 : calls % 5 === 0 ? 2 * interval : interval;
		// Measuring takes real time, which a playing track doesn't wait for.
		clock = refreshes;
		setImmediate(callback, refreshes);
	};
	const uploads = [];
	replies = (path) => uploads.push(path) && { ok: true };
	const tracks = [{ kind: 'video' }, { kind: 'audio' }];
	const output = await capture();
	clock = 70;
	if (only) {
		output.attach(tracks.find(({ kind }) => kind === only));
		return output.stop(0, 0);
	}
	output.attach(tracks[0]);
	output.attach(tracks[1], named);
	// A track that waits for anything here would play on unread and unheard.
	assert.deepEqual([screen.srcObject.tracks, ...played], [[tracks[0]], [tracks[1]]]);
	assert.throws(() => output.attach({ kind: 'audio' }), /duplicate audio/);
	while (uploads.filter((path) => path === 'frame').length <= coalesced) await new Promise(setImmediate);
	const frame = { rtpTimestamp, mediaTime, presentedFrames: 1 };
	// A frame displayed before capture attached matches nothing.
	present(60, { rtpTimestamp: rtpTimestamp && rtpTimestamp - 1, mediaTime: mediaTime - 0.033, expectedDisplayTime: 58, presentationTime: 58 - feedback });
	present(95, { ...frame, expectedDisplayTime: 92, presentationTime: 92 - feedback });
	// A repeated callback for the same frame keeps its first display.
	present(110, { ...frame, expectedDisplayTime: 108, presentationTime: 108 - feedback });
	return output.stop(20000.1, 20000 - performance.timeOrigin);
}

for (const [name, shown_ms, frame] of [
	['a WebRTC', 20108, { rtpTimestamp: 9000, timestamp: 36008286000, mediaTime: 0.017 }],
	// Handed over at 92, composited at 95. Callbacks round its media time either way.
	['a page-fed', 20111, { timestamp: 230833, mediaTime: 0.2308 }],
	['a page-fed, rounded up,', 20111, { timestamp: 230833, mediaTime: 0.2309 }],
]) {
	test(`capture times ${name} track at display and audible playout on the host clock`, async () => {
		const { timestamps, presentation } = await record(frame);
		const { origin_ms, video, audio } = timestamps;
		assert.equal(origin_ms, 20000.1);
		assert.deepEqual([video.length, audio.length], [1, 1]);
		// Headless output reports no scanout, so the next refresh shows the frame.
		assert.ok(Math.abs(video[0].capture_ms - shown_ms) < 0.01);
		assert.ok(Math.abs(audio[0].capture_ms - 20100) < 0.01);
		assert.deepEqual(presentation, {
			audio_output_ms: 30, refresh_ms: 16, playing_refresh_ms: 16, display_feedback_ms: 0, scanout_ms: 16,
			decoded_frames: 1, presented_frames: 1, estimated_frames: 0,
		});
	});
}

test('a display that reports its scanout is not delayed twice', async () => {
	const { timestamps, presentation } = await record({ rtpTimestamp: 9000, timestamp: 0, mediaTime: 0, feedback: 15 });
	assert.ok(Math.abs(timestamps.video[0].capture_ms - 20092) < 0.01);
	assert.equal(presentation.scanout_ms, 0);
	assert.deepEqual([scanout(-0.3, 16.7), scanout(16.3, 16.7)], [16.7, 0]);
});

test('a page-fed frame takes the next refresh, whatever Chromium expects', () => {
	const at = (refresh, presentationTime) =>
		composited(refresh, { presentationTime, expectedDisplayTime: 5000 }, 16);
	assert.deepEqual(at(160, 150), { at: 160, feedback: 0 });
	assert.deepEqual(at(160, 159.9), { at: 160, feedback: 0 });
	assert.deepEqual(at(160, 160.1), { at: 160, feedback: 0 });
	// The callback of a frame handed over just after a refresh can still name that refresh.
	assert.deepEqual(at(160, 163), { at: 176, feedback: 0 });
	// One handed over well after a refresh never snaps back to it.
	assert.deepEqual(at(176, 160.25), { at: 176, feedback: 0 });
	// A callback that coalesced two refreshes late.
	assert.deepEqual(at(192, 150), { at: 160, feedback: 32 });
	assert.deepEqual(composited(192, { rtpTimestamp: 1, presentationTime: 150, expectedDisplayTime: 151 }, 16), { at: 151, feedback: 1 });
});

test('a page-fed frame always scans out, and a late compositor stays visible', async () => {
	// The runner refuses a refresh of feedback beside a refresh of scanout.
	const { timestamps, presentation } = await record({ timestamp: 0, mediaTime: 0, feedback: 20 });
	assert.deepEqual([presentation.scanout_ms, presentation.display_feedback_ms], [16, 16]);
	assert.ok(Math.abs(timestamps.video[0].capture_ms - 20095) < 0.01);
});

test('audio named at another rate is accepted', async () => {
	const { timestamps } = await record({ timestamp: 0, mediaTime: 0, rate: 44100, named: 44100 });
	assert.equal(timestamps.audio.length, 1);
});

test('a single early callback cannot hide a throttled display or shorten scanout', async () => {
	const { presentation } = await record({ timestamp: 0, mediaTime: 0, interval: 32 });
	assert.deepEqual([presentation.refresh_ms, presentation.scanout_ms], [32, 32]);
});

test('a display that slows down once video plays is reported', async () => {
	const { presentation } = await record({ timestamp: 0, mediaTime: 0, playing: 33 });
	assert.deepEqual([presentation.refresh_ms, presentation.playing_refresh_ms], [16, 33]);
});

test('frames without a callback are kept and counted as estimates', async () => {
	const { timestamps, presentation } = await record({ timestamp: 0, mediaTime: 0, coalesced: 2 });
	assert.equal(timestamps.video.length, 3);
	const { decoded_frames, presented_frames, estimated_frames } = presentation;
	assert.deepEqual([decoded_frames, presented_frames, estimated_frames], [3, 1, 2]);
});

test('an unreported output latency fails the capture', async () => {
	await assert.rejects(record({ timestamp: 0, mediaTime: 0, latency: 0 }), /output latency/);
});

test('a capture without both tracks fails', async () => {
	await assert.rejects(record({ timestamp: 0, mediaTime: 0, only: 'video' }), /expected audio and video/);
});
