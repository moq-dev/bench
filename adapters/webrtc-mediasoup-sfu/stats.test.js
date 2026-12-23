import assert from 'node:assert/strict';
import test from 'node:test';
import { observe } from './stats.js';

const rids = ['r0', 'r1', 'r2'];
const sdp = (direction, extra = '') =>
	`v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 100\r\na=rtpmap:100 opus/48000/2\r\nm=video 9 UDP/TLS/RTP/SAVPF 101 102\r\n` +
	`a=rtpmap:101 H264/90000\r\na=rtpmap:102 rtx/90000\r\n${extra}` +
	rids.map((rid) => `a=rid:${rid} ${direction}\r\n`).join('') +
	`a=simulcast:${direction} ${rids.join(';')}\r\n`;

function fixture(sending) {
	const type = sending ? 'outbound-rtp' : 'inbound-rtp';
	const bytes = sending ? { bytesSent: 110, retransmittedBytesSent: 10 } : { bytesReceived: 80 };
	const video = (rid, i) => ({
		type, kind: 'video', transportId: 'transport', codecId: 'h264', ...bytes,
		...(sending
			? {
					rid, active: true, framesSent: 30, frameWidth: 320 << i, frameHeight: 180 << i, encoderImplementation: 'encoder',
					qualityLimitationReason: 'none', qualityLimitationDurations: { bandwidth: 0, cpu: 0, none: 1, other: 0 },
				}
			: { decoderImplementation: 'decoder' }),
	});
	const stats = new Map(
		Object.entries({
			audio: { type, kind: 'audio', transportId: 'transport', codecId: 'opus', ...bytes },
			...Object.fromEntries((sending ? rids : ['video']).map((rid, i) => [rid, video(rid, i)])),
			...(!sending && { probator: { type, kind: 'video', mid: 'probator', transportId: 'transport', bytesReceived: 9 } }),
			opus: { type: 'codec', mimeType: 'audio/opus', sdpFmtpLine: 'minptime=10;stereo=0;useinbandfec=1' },
			h264: { type: 'codec', mimeType: 'video/H264' },
			transport: { type: 'transport', selectedCandidatePairId: 'pair' },
			pair: { type: 'candidate-pair', state: 'in-progress', nominated: true, localCandidateId: 'near', remoteCandidateId: 'far' },
			near: { protocol: 'udp', address: '10.231.0.1', port: 4000 },
			far: { protocol: 'udp', address: '10.231.0.2', port: 5000 },
		}),
	);
	return {
		stats,
		tuple: { protocol: 'udp', localAddress: '10.231.0.2', localPort: 5000, remoteIp: '10.231.0.1', remotePort: 4000 },
		local: sdp('send'),
		remote: sdp('recv'),
		encodings: sending ? rids.map((rid, i) => ({ rid, active: true, scaleResolutionDownBy: 4 >> i })) : undefined,
		up: sending,
	};
}

test('sender reports its ladder, path and offered media', () => {
	const { sender, simulcast, ...result } = observe(fixture(true));
	assert.deepEqual(result, {
		transport: 'webrtc-udp', video_codec: 'h264', audio_codec: 'opus', encoder: 'encoder',
		ice_pair: { local: '10.231.0.1:4000', remote: '10.231.0.2:5000' },
		encoded_bytes: { up: 400 },
	});
	assert.deepEqual(simulcast.encodings.map((entry) => entry.scale_resolution_down_by), [4, 2, 1]);
	assert.deepEqual(simulcast.sdp_rids, rids);
	assert.deepEqual(simulcast.sdp_video_codecs, ['h264']);
	assert.deepEqual(simulcast.layers.map(({ rid, codec, frame_height }) => [rid, codec, frame_height]),
		[['r0', 'video/h264', 180], ['r1', 'video/h264', 360], ['r2', 'video/h264', 720]]);
});

test('receiver ignores the bandwidth prober', () => {
	const { receiver, ...result } = observe(fixture(false));
	assert.deepEqual(result, {
		transport: 'webrtc-udp', video_codec: 'h264', audio_codec: 'opus', decoder: 'decoder',
		ice_pair: { local: '10.231.0.1:4000', remote: '10.231.0.2:5000' },
	});
	assert.equal(receiver.rows.length, 2);
});

test('a dormant RID stays in the ladder without a codec', () => {
	const input = fixture(true);
	const top = input.stats.get('r2');
	Object.assign(top, { framesSent: 0, bytesSent: 0, retransmittedBytesSent: 0, codecId: undefined, encoderImplementation: undefined });
	const { encoded_bytes, simulcast } = observe(input);
	assert.deepEqual(encoded_bytes, { up: 300 });
	assert.equal(simulcast.layers[2].frames_sent, 0);
	assert.equal(simulcast.layers[2].codec, undefined);
});

test('the ladder reports only what both descriptions negotiated', () => {
	const input = fixture(true);
	input.remote = sdp('recv', 'a=rtpmap:103 VP8/90000\r\n').replace('recv r0;r1;r2', 'recv r0;~r1');
	const { simulcast } = observe(input);
	assert.deepEqual(simulcast.sdp_rids, ['r0']);
	assert.deepEqual(simulcast.sdp_video_codecs, ['h264', 'vp8']);
});

for (const [row, change] of [
	['far', { address: undefined }],
	['far', { port: 5001 }],
	['near', { address: '10.0.0.1' }],
	['near', { protocol: 'tcp' }],
	['pair', { nominated: false }],
	['audio', { transportId: 'other' }],
	['audio', { bytesSent: undefined }],
	['audio', { type: 'other' }],
	['r1', { type: 'other' }],
	['r1', { retransmittedBytesSent: undefined }],
	['r1', { bytesSent: 0 }],
	['r0', { encoderImplementation: undefined }],
	['opus', { mimeType: 'audio/PCMU' }],
	['opus', { sdpFmtpLine: 'minptime=10;stereo=1' }],
	['h264', { mimeType: 'video/VP8' }],
]) {
	test('reject ' + JSON.stringify([row, change]), () => {
		const input = fixture(true);
		Object.assign(input.stats.get(row), change);
		assert.throws(() => observe(input), /RTP|Opus|backend|ICE|path/);
	});
}
