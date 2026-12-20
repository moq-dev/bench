import assert from 'node:assert/strict';
import test from 'node:test';
import { observe, sample } from './stats.mjs';

function peer(sending) {
	const bytes = sending ? { bytesSent: 100 } : { bytesReceived: 80 };
	const rtp = {
		type: sending ? 'outbound-rtp' : 'inbound-rtp',
		transportId: 'transport',
		ssrc: 1001,
		mid: '0',
		...bytes,
	};
	const rows = new Map(
		Object.entries({
			audio: { ...rtp, kind: 'audio', codecId: 'opus', ssrc: sending ? 2001 : 2001 },
			video: {
				...rtp,
				kind: 'video',
				codecId: 'h264',
				...(sending ? { encoderImplementation: 'encoder' } : { decoderImplementation: 'decoder' }),
			},
			opus: {
				mimeType: 'audio/opus',
				clockRate: 48000,
				channels: 2,
				sdpFmtpLine: 'minptime=10',
			},
			h264: { mimeType: 'video/H264', clockRate: 90000, sdpFmtpLine: 'packetization-mode=1' },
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

test('record the selected pair and separate video and audio jitter counters', async () => {
	const sender = peer(true);
	const receiver = peer(false);
	sender.rows.get('transport').type = 'transport';
	Object.assign(sender.rows.get('pair'), { availableOutgoingBitrate: 2300000, currentRoundTripTime: 0 });
	Object.assign(sender.rows.get('video'), {
		targetBitrate: 600000,
		frameWidth: 320,
		frameHeight: 180,
		qualityLimitationReason: 'bandwidth',
		qualityLimitationDurations: { bandwidth: 2 },
	});
	Object.assign(receiver.rows.get('video'), { framesDecoded: 55, framesDropped: 0, packetsLost: 1 });
	receiver.rows.get('audio').jitterBufferDelay = 17;
	const point = await sample(sender, receiver, 2000);
	assert.equal(point.availableOutgoingBitrate, 2300000);
	assert.equal(point.currentRoundTripTime, 0);
	assert.equal(point.targetBitrate, 600000);
	assert.deepEqual([point.frameWidth, point.frameHeight], [320, 180]);
	assert.equal(point.qualityLimitationDurations[point.qualityLimitationReason], 2);
	assert.equal(point.video.framesDecoded, 55);
	assert.equal(point.video.framesDropped, 0);
	assert.equal(point.video.packetsLost, 1);
	assert.equal(point.audio.jitterBufferDelay, 17);
});

test('retains negotiated formats and stream associations', async () => {
	const result = await observe(peer(true), peer(false), 'sender', 5000, '127.0.0.1:3000');
	assert.deepEqual(result.negotiated, {
		audio: {
			mimeType: 'audio/opus',
			clockRate: 48000,
			channels: 2,
			sdpFmtpLine: 'minptime=10',
		},
		video: { mimeType: 'video/H264', clockRate: 90000, sdpFmtpLine: 'packetization-mode=1' },
	});
	assert.deepEqual(result.stream, {
		video: { send: 1001, receive: 1001 },
		audio: { send: 2001, receive: 2001 },
		mid: '0',
	});
});
