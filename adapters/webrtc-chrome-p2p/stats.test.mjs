import assert from 'node:assert/strict';
import test from 'node:test';
import { observe } from './stats.mjs';

function peer(sending) {
	const bytes = sending ? { bytesSent: 100 } : { bytesReceived: 80 };
	const rtp = { type: sending ? 'outbound-rtp' : 'inbound-rtp', transportId: 'transport', ...bytes };
	const rows = new Map(
		Object.entries({
			audio: { ...rtp, kind: 'audio', codecId: 'opus' },
			video: {
				...rtp,
				kind: 'video',
				codecId: 'h264',
				...(sending ? { encoderImplementation: 'encoder' } : { decoderImplementation: 'decoder' }),
			},
			opus: { mimeType: 'audio/opus' },
			h264: { mimeType: 'video/H264' },
			transport: { selectedCandidatePairId: 'pair' },
			pair: { state: 'succeeded', localCandidateId: 'local', remoteCandidateId: 'remote' },
			local: {
				protocol: 'udp',
				address: '127.0.0.1',
				port: 4000,
				relatedAddress: '127.0.0.1',
				relatedPort: 3000,
			},
			remote: { protocol: 'udp', address: '127.0.0.2', port: 5000 },
		}),
	);
	return { rows, getStats: async () => rows };
}

for (const mode of ['sender', 'receiver']) {
	test(mode + ' accounts for payload before loss on its shaped leg', async () => {
		const result = await observe(peer(true), peer(false), mode, 5000, '127.0.0.1:3000');
		assert.deepEqual(result.encoded_bytes, mode === 'sender' ? { up: 200 } : { down: 200 });
		assert.equal(result.received_bytes, 160);
		assert.equal(result.ice_pair.local, '127.0.0.1:3000');
		assert.equal(result.ice_pair.remote, '127.0.0.2:5000');
	});
}

for (const [row, change] of [
	['remote', { address: '127.0.0.1' }],
	['local', { relatedAddress: '10.0.0.1' }],
	['remote', { protocol: 'tcp' }],
	['audio', { transportId: 'other' }],
	['opus', { mimeType: 'audio/PCMU' }],
	['h264', { mimeType: 'video/VP8' }],
	['video', { encoderImplementation: undefined }],
	['audio', { bytesSent: undefined }],
]) {
	test('reject ' + JSON.stringify([row, change]), async () => {
		const sender = peer(true);
		Object.assign(sender.rows.get(row), change);
		await assert.rejects(observe(sender, peer(false), 'sender', 5000, '127.0.0.1:3000'));
	});
}
