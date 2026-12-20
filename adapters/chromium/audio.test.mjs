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
