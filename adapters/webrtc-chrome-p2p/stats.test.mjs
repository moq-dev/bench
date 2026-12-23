import assert from 'node:assert/strict';
import test from 'node:test';
import { observe, sample } from './stats.mjs';

function peer(sending) {
	const rtp = {
		type: sending ? 'outbound-rtp' : 'inbound-rtp',
		transportId: 'transport',
		...(sending ? { bytesSent: 110, retransmittedBytesSent: 10 } : { bytesReceived: 80 }),
	};
	const backend = sending ? { encoderImplementation: 'encoder' } : { decoderImplementation: 'decoder' };
	const rows = new Map(
		Object.entries({
			audio: { ...rtp, kind: 'audio', codecId: 'opus' },
			video: { ...rtp, kind: 'video', codecId: 'h264', ...backend },
			opus: { type: 'codec', mimeType: 'audio/opus' },
			h264: { type: 'codec', mimeType: 'video/H264' },
			transport: { type: 'transport', selectedCandidatePairId: 'pair' },
			pair: {
				type: 'candidate-pair',
				state: 'in-progress',
				nominated: true,
				localCandidateId: 'local',
				remoteCandidateId: 'remote',
				availableOutgoingBitrate: 2300000,
			},
			local: { protocol: 'udp', address: '10.231.0.1', port: 4000 },
			remote: { protocol: 'udp', address: '10.231.0.2', port: 5000 },
		}),
	);
	return { rows, getStats: async () => rows };
}

for (const sending of [true, false]) {
	test(`${sending ? 'sender' : 'receiver'} reports its own media and path`, async () => {
		const { raw, ...result } = await observe(peer(sending), sending);
		assert.deepEqual(result, {
			transport: 'webrtc-udp',
			video_codec: 'h264',
			audio_codec: 'opus',
			ice_pair: { local: '10.231.0.1:4000', remote: '10.231.0.2:5000' },
			backend: sending ? 'encoder' : 'decoder',
			bytes: sending ? 200 : 160,
		});
		assert.equal(raw.pair.nominated, true);
	});
}

for (const [row, change] of [
	['remote', { address: undefined }],
	['remote', { protocol: 'tcp' }],
	['pair', { nominated: false }],
	['audio', { transportId: 'other' }],
	['audio', { bytesSent: undefined }],
	['video', { retransmittedBytesSent: undefined }],
	['opus', { mimeType: 'audio/PCMU' }],
	['h264', { mimeType: 'video/VP8' }],
	['video', { encoderImplementation: undefined }],
	['video', { type: 'other' }],
]) {
	test('reject ' + JSON.stringify([row, change]), async () => {
		const pc = peer(true);
		Object.assign(pc.rows.get(row), change);
		await assert.rejects(observe(pc, true), /RTP|stats|ICE/);
	});
}

test('trace the estimate and each stream', async () => {
	const pc = peer(true);
	Object.assign(pc.rows.get('video'), { targetBitrate: 600000, frameHeight: 180, qualityLimitationReason: 'bandwidth' });
	assert.deepEqual(JSON.parse(JSON.stringify(await sample(pc, 2000))), {
		elapsed_ms: 2000,
		availableOutgoingBitrate: 2300000,
		audio: { bytesSent: 110 },
		video: { targetBitrate: 600000, bytesSent: 110, frameHeight: 180, qualityLimitationReason: 'bandwidth' },
	});
});
