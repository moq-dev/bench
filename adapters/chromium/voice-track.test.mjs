import assert from 'node:assert/strict';
import { test } from 'node:test';

test('a clip starts after it is requested and each block follows its last sample', async () => {
	let clock = 0;
	let play;
	const posted = [];
	const written = [];
	const done = Promise.withResolvers();
	globalThis.self = {};
	globalThis.postMessage = (data) => posted.push(data);
	globalThis.AudioData = class {
		constructor(init) {
			Object.assign(this, init);
		}
		close() {}
	};
	performance.now = () => clock - performance.timeOrigin;
	globalThis.setTimeout = (callback, ms) =>
		setImmediate(() => {
			const at = clock + ms;
			// Request the clip between two blocks.
			if (play && at > 23) {
				clock = 23;
				self.onmessage({ data: { pcm: play } });
				play = undefined;
			}
			clock = at;
			callback();
		});
	play = new Int16Array(1440).fill(1234, 0, 480).fill(5678, 480, 960).fill(999, 960);
	const blocked = Promise.withResolvers();
	let unblock;
	const writable = new WritableStream({
		write({ timestamp, data }) {
			written.push({ at: Math.round(clock), timestamp, first: data[0], last: data[479] });
			if (written.length === 6) {
				blocked.resolve();
				return new Promise((resolve) => { unblock = resolve; });
			}
			if (written.length < 9) return;
			done.resolve();
			return new Promise(() => {});
		},
	});
	await import('./voice-track.mjs');
	self.onmessage({ data: { writable } });
	await blocked.promise;
	assert.deepEqual(posted, [{ ready: true }]);
	unblock();
	await done.promise;

	assert.deepEqual(posted.shift(), { ready: true });
	const [{ started }, { handoffs }] = posted;
	assert.deepEqual([started.origin, started.handoff, ...handoffs].map(Math.round), [30, 50, 50, 70]);
	assert.equal(posted.length, 2);
	const block = (at, value) => ({ at, timestamp: (at - 10) * 1000, first: value, last: value });
	assert.deepEqual(written, [
		block(0, 0), block(10, 0), block(20, 0), block(30, 0), block(40, 1234), block(50, 5678), block(60, 999), block(70, 0), block(80, 0),
	]);
});
