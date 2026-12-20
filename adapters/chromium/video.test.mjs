import assert from 'node:assert/strict';
import test from 'node:test';
import { copyI420 } from './video.mjs';

test('copies native I420 without requesting a conversion', async () => {
	const pixels = new Uint8Array(6).map((_, index) => index + 1);
	const frame = {
		visibleRect: { width: 2, height: 2 },
		format: 'I420',
		allocationSize(...options) {
			assert.equal(options.length, 0);
			return pixels.length;
		},
		async copyTo(destination, ...options) {
			assert.equal(options.length, 0);
			destination.set(pixels);
		},
	};
	assert.deepEqual([...await copyI420(frame)], [2, 0, 2, 0, 1, 2, 3, 4, 5, 6]);
});

test('rejects decoded formats other than native I420', async () => {
	const frame = {
		visibleRect: { width: 2, height: 2 },
		format: 'NV12',
		allocationSize: () => 6,
		copyTo: () => assert.fail('must reject before copying'),
	};
	await assert.rejects(copyI420(frame), /expected decoded I420/);
});
