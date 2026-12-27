import assert from 'node:assert/strict';
import test from 'node:test';
import {
	bufferWait, bufferWaits, codecNames, conversation, currentPath, encodedBytes, features, latencyBudget, media, mirror, peerHistory,
	observeRed, parseRed, pinCandidate, redEvidence, redMedia, reportedBytes, requestNack, sample, settled,
} from './webrtc-stats.mjs';

const RIDS = ['q', 'h', 'f'];
const PATH = { local: '10.231.0.1:4000', remote: '10.231.0.2:5000' };
const OPUS = 'minptime=10;useinbandfec=1';
const report = (rows) => new Map(Object.entries(rows).map(([id, row]) => [id, { id, ...row }]));

// Every row a connected transport adds to a report.
const connection = () => ({
	transport: { type: 'transport', selectedCandidatePairId: 'pair', iceState: 'connected', dtlsState: 'connected' },
	// A selected pair drops to in-progress during every consent check.
	pair: { type: 'candidate-pair', state: 'in-progress', nominated: true, localCandidateId: 'near', remoteCandidateId: 'far', availableOutgoingBitrate: 2300000 },
	near: { type: 'local-candidate', candidateType: 'host', protocol: 'udp', address: '10.231.0.1', port: 4000 },
	far: { type: 'remote-candidate', candidateType: 'host', protocol: 'udp', address: '10.231.0.2', port: 5000 },
	opus: { type: 'codec', mimeType: 'audio/opus', payloadType: 111, sdpFmtpLine: OPUS, transportId: 'transport' },
	h264: { type: 'codec', mimeType: 'video/H264', transportId: 'transport', sdpFmtpLine: 'packetization-mode=1;profile-level-id=42E01F' },
});

const outbound = { type: 'outbound-rtp', transportId: 'transport', bytesSent: 110, retransmittedBytesSent: 10 };
const inbound = { type: 'inbound-rtp', transportId: 'transport', bytesReceived: 80 };

// One call's media, with a video layer per RID.
function call({ sending, rids = [undefined] }) {
	const rtp = sending ? outbound : inbound;
	const video = rids.map((rid, i) => [
		rid ?? 'video',
		{
			...rtp, kind: 'video', mid: '8', codecId: 'h264', remoteId: 'sr-video',
			...(sending ? {
				rid, active: true, framesSent: 30, frameWidth: 320 << i, frameHeight: 180 << i, encoderImplementation: 'encoder',
				qualityLimitationReason: 'none', qualityLimitationDurations: { bandwidth: 0, cpu: 0, none: 1, other: 0 },
			} : { decoderImplementation: 'decoder' }),
		},
	]);
	return report({
		...connection(), audio: { ...rtp, kind: 'audio', mid: '5', codecId: 'opus', remoteId: 'sr-audio', targetBitrate: 41000 }, ...Object.fromEntries(video),
		...(!sending && {
			probator: { ...rtp, kind: 'video', mid: 'probator', codecId: undefined },
			'sr-audio': { type: 'remote-outbound-rtp', bytesSent: 90 }, 'sr-video': { type: 'remote-outbound-rtp', bytesSent: 90 },
		}),
	});
}

const videoSection = (direction, list = RIDS.join(';'), extra = '') =>
	[`m=video 9 UDP/TLS/RTP/SAVPF 102 103${extra && ' 104'}`, 'a=mid:8', 'a=rtpmap:102 H264/90000', 'a=rtpmap:103 rtx/90000', ...(extra ? [extra] : []),
		...RIDS.map((rid) => `a=rid:${rid} ${direction}`), `a=simulcast:${direction} ${list}`, ''].join('\r\n');
const audioSection = 'm=audio 9 UDP/TLS/RTP/SAVPF 63 111\r\na=mid:5\r\na=rtpmap:63 red/48000/2\r\na=rtpmap:111 opus/48000/2\r\n';
// LiveKit's client keeps idle sections for tracks it might receive.
const idle = 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:3\r\na=rtpmap:96 VP8/90000\r\n';

const simulcast = () => ({
	stats: call({ sending: true, rids: RIDS }), sending: true, encodings: RIDS.map((rid, i) => ({ rid, active: true, scaleResolutionDownBy: 4 >> i })),
	local: idle + audioSection + videoSection('send'), remote: idle + audioSection + videoSection('recv'),
});

test('each end of a peer call reports its own media and path', () => {
	const common = { transport: 'webrtc-udp', video_codec: 'h264', audio_codec: 'opus', ice_pair: PATH };
	const sent = media({ stats: call({ sending: true }), sending: true });
	assert.deepEqual(sent.manifest, {
		...common, encoder: 'encoder', h264_profile: '42e01f', audio_bitrate_bps: 41000, opus_mode: null,
		quality_limitation_reason: 'none',
		quality_limitation_durations: { bandwidth: 0, cpu: 0, none: 1, other: 0 }, cpu_limited_pct: 0,
	});
	assert.equal(encodedBytes(sent.streams), 200);
	// mediasoup's bandwidth prober carries no media.
	const received = media({ stats: call({ sending: false }), sending: false });
	assert.deepEqual(received.manifest, { ...common, decoder: 'decoder' });
	assert.equal(encodedBytes(received.streams), 160);
	assert.equal(received.raw.streams.length, 2);
	assert.equal(received.raw.pair.nominated, true);
});

test('reports the maximum CPU limitation fraction across sending layers', () => {
	const input = simulcast();
	Object.assign(input.stats.get('h'), { qualityLimitationReason: 'cpu', qualityLimitationDurations: { bandwidth: 2, cpu: 1, none: 1, other: 0 } });
	Object.assign(input.stats.get('f'), { qualityLimitationReason: 'cpu', qualityLimitationDurations: { bandwidth: 0, cpu: 2, none: 2, other: 0 } });
	assert.equal(media(input).manifest.cpu_limited_pct, 50);
	Object.assign(input.stats.get('f'), { framesSent: 0, bytesSent: 0, retransmittedBytesSent: 0 });
	assert.equal(media(input).manifest.cpu_limited_pct, 25);
});

test('a single sender reports all four durations and handles an empty interval', () => {
	const stats = call({ sending: true });
	const durations = { bandwidth: 2, cpu: 1, none: 3, other: 4 };
	stats.get('video').qualityLimitationDurations = durations;
	const { manifest } = media({ stats, sending: true });
	assert.equal(manifest.cpu_limited_pct, 10);
	assert.deepEqual(manifest.quality_limitation_durations, durations);
	stats.get('video').qualityLimitationDurations = { bandwidth: 0, cpu: 0, none: 0, other: 0 };
	assert.equal(media({ stats, sending: true }).manifest.cpu_limited_pct, 0);
	delete stats.get('video').qualityLimitationDurations.cpu;
	assert.throws(() => media({ stats, sending: true }), /quality limitation/);
});

test('offered media counts each payload once, however often it is resent', () => {
	const { manifest, streams } = media(simulcast());
	assert.equal(encodedBytes(streams), 400);
	assert.deepEqual(manifest.simulcast.layers.map((layer) => layer.bytes_sent), [100, 100, 100]);
});

test("an SFU's own counters show what it offered, not what survived the link", () => {
	const stats = call({ sending: false });
	const { streams } = media({ stats, sending: false });
	assert.equal(reportedBytes(stats, streams), 180);
	stats.delete('sr-audio');
	assert.throws(() => reportedBytes(stats, streams), /missing RTP sender counters/);
});

test('a simulcast sender reports every negotiated layer', () => {
	const { encodings, sdp_rids, sdp_video_codecs, layers } = media(simulcast()).manifest.simulcast;
	assert.deepEqual(encodings.map((entry) => [entry.rid, entry.scale_resolution_down_by]), [['q', 4], ['h', 2], ['f', 1]]);
	assert.deepEqual(sdp_rids, RIDS);
	assert.deepEqual(sdp_video_codecs, ['h264']);
	assert.deepEqual(layers.map(({ rid, codec, frame_height }) => [rid, codec, frame_height]), [['q', 'video/h264', 180], ['h', 'video/h264', 360], ['f', 'video/h264', 720]]);
});

test('the ladder exposes RIDs and codecs that the SFU did not accept', () => {
	const refused = { ...simulcast(), remote: idle + audioSection + videoSection('recv', 'q;~h;f', 'a=rtpmap:104 VP8/90000') };
	const ladder = media(refused).manifest.simulcast;
	assert.deepEqual(ladder.sdp_rids, ['q', 'f']);
	assert.deepEqual(ladder.sdp_video_codecs, ['h264', 'vp8']);
	const single = { ...simulcast(), remote: idle + audioSection + videoSection('recv').replace(/a=simulcast.*\r\n/, '') };
	assert.deepEqual(media(single).manifest.simulcast.sdp_rids, []);
});

test('a dormant layer stays in the ladder without a codec or encoder', () => {
	const input = simulcast();
	Object.assign(input.stats.get('f'), { framesSent: 0, bytesSent: 0, retransmittedBytesSent: 0, codecId: undefined, encoderImplementation: undefined });
	const { manifest, streams } = media(input);
	assert.equal(encodedBytes(streams), 300);
	assert.deepEqual([manifest.encoder, manifest.video_codec], ['encoder', 'h264']);
	const layer = manifest.simulcast.layers[2];
	assert.deepEqual([layer.rid, layer.frames_sent, layer.codec, layer.encoder], ['f', 0, undefined, undefined]);
});

test('a layer keeps the size it had when the clip ended', () => {
	const input = simulcast();
	const ended = new Map([...input.stats].map(([id, row]) => [id, { ...row }]));
	for (const rid of RIDS) delete input.stats.get(rid).frameHeight;
	assert.deepEqual(media({ ...input, ended }).manifest.simulcast.layers.map((layer) => layer.frame_height), [180, 360, 720]);
});

for (const [row, change] of [
	['far', { address: undefined }],
	['far', { protocol: 'tcp' }],
	['pair', { nominated: false }],
	['transport', { iceState: 'disconnected' }],
	['transport', { dtlsState: 'failed' }],
	['transport', { selectedCandidatePairId: undefined }],
	['audio', { transportId: 'other' }],
	['audio', { bytesSent: undefined }],
	['audio', { retransmittedBytesSent: undefined }],
	['audio', { type: 'other' }],
	['h', { type: 'other' }],
	['h', { bytesSent: 0 }],
	['h', { retransmittedBytesSent: undefined }],
	['h', { codecId: 'opus' }],
	['q', { encoderImplementation: undefined }],
	['opus', { mimeType: 'audio/PCMU' }],
	['opus', { sdpFmtpLine: 'minptime=10;stereo=1' }],
	['h264', { mimeType: 'video/VP8' }],
])
	test('void media with ' + JSON.stringify([row, change]), () => {
		const input = simulcast();
		Object.assign(input.stats.get(row), change);
		assert.throws(() => media(input), /RTP|Opus|backend|ICE|transport/);
	});

test('the path must mirror the tuple mediasoup selected', () => {
	const { manifest } = media(simulcast());
	const tuple = { protocol: 'udp', localAddress: '10.231.0.2', localPort: 5000, remoteIp: '10.231.0.1', remotePort: 4000 };
	mirror(manifest, tuple);
	for (const change of [{ localPort: 5001 }, { remoteIp: '10.0.0.1' }, { protocol: 'tcp' }])
		assert.throws(() => mirror(manifest, { ...tuple, ...change }), /another path/);
});

test('the latency budget is read back from the live receivers', () => {
	const receivers = (target) => [{ jitterBufferTarget: target }, { jitterBufferTarget: target }];
	const budget = { requested_min_ms: 200, requested_max_ms: 1000, applied_max_ms: null };
	assert.deepEqual(latencyBudget(receivers(null), 200, 1000), { latency_budget: { ...budget, applied_min_ms: null } });
	assert.deepEqual(latencyBudget(receivers(200), 200, 1000), { latency_budget: { ...budget, applied_min_ms: 200 } });
	assert.deepEqual(latencyBudget(receivers(200), null, null), {});
});

function conversing() {
	return report({
		...connection(),
		red: { type: 'codec', mimeType: 'audio/red', payloadType: 63, sdpFmtpLine: '111/111', transportId: 'transport' },
		sent: { ...outbound, kind: 'audio', codecId: 'red' }, received: { ...inbound, kind: 'audio', codecId: 'opus' },
	});
}

test('a conversation resolves RED to the Opus it carries', () => {
	const { sent, received, codec, hop } = conversation(conversing());
	assert.deepEqual([sent.id, received.id, hop], ['sent', 'received', PATH]);
	assert.deepEqual([codec.send.mimeType, codec.send.sdpFmtpLine, codec.send.wire], ['audio/opus', OPUS, 'audio/red 111/111']);
	assert.equal(codec.receive.wire, 'audio/opus ' + OPUS);
});

for (const [row, change, reason] of [
	['far', { protocol: 'tcp' }, /ICE/],
	['pair', { nominated: false }, /ICE/],
	['received', { transportId: 'other' }, /unbundled/],
	['received', { type: 'gone' }, /one audio stream/],
	['received', { kind: 'video' }, /one audio stream/],
	['received', { codecId: 'h264' }, /unexpected codec/],
	['red', { sdpFmtpLine: '111/112' }, /RED/],
])
	test('void a conversation with ' + JSON.stringify([row, change]), () => {
		const stats = conversing();
		Object.assign(stats.get(row), change);
		assert.throws(() => conversation(stats), reason);
	});

test('a conversation must stay on UDP at both ends', () => {
	const stats = conversing();
	for (const end of ['near', 'far']) stats.get(end).protocol = 'tcp';
	assert.throws(() => conversation(stats), /left UDP/);
	assert.throws(() => currentPath(stats), /left UDP/);
});

test('the current path names the bound socket behind a mapped address', () => {
	const stats = report(connection());
	Object.assign(stats.get('near'), { candidateType: 'prflx', address: '1.2.3.4', port: 9, relatedAddress: '10.231.0.1', relatedPort: 4000 });
	assert.deepEqual(currentPath(stats), { ...PATH, local_type: 'prflx', remote_type: 'host' });
	stats.get('far').address = '';
	assert.equal(currentPath(stats).remote, null);
	delete stats.get('transport').selectedCandidatePairId;
	assert.equal(currentPath(stats), undefined);
});

test('peer history follows only the caller and collapses repeats', () => {
	const entry = (participant, remoteAddress, msg = 'selected ICE candidate pair changed') => ({ msg, participant, pair: { remoteAddress, remotePort: 9 } });
	const logs = [entry('agent', 'x'), entry('caller', 'a'), entry('caller', 'a'), entry('caller', 'b', 'other'), entry('caller', 'c')];
	assert.deepEqual(peerHistory(logs), ['a:9', 'c:9']);
});

test('a trace point keeps the estimate and each named stream', () => {
	const stats = report({
		...connection(), mic: { type: 'outbound-rtp', kind: 'audio', bytesSent: 5 },
		video: { type: 'inbound-rtp', kind: 'video', packetsLost: 1, frameHeight: 180, ignored: 1 },
	});
	assert.deepEqual(JSON.parse(JSON.stringify(sample(stats, ({ kind }) => kind))), {
		availableOutgoingBitrate: 2300000, audio: { bytesSent: 5 }, video: { packetsLost: 1, frameHeight: 180 },
	});
});

const redPayload = () => Uint8Array.from([
	0x80 | 111, 0x0f, 0x80 | 0x00, 0x04, // Opus, 992 timestamp ticks earlier, four bytes.
	111, 1, 2, 3, 4, // Redundant Opus block, then the primary block.
	5, 6, 7,
]);

test('parses only non-empty, well-formed RED blocks as redundant media', () => {
	assert.deepEqual(parseRed(redPayload()), {
		malformed: false, primary_payload_type: 111,
		redundant: [{ payload_type: 111, timestamp_offset: 992, length: 4 }], primary_length: 3,
	});
	assert.deepEqual(parseRed(new Uint8Array()), { malformed: true });
	assert.deepEqual(parseRed(Uint8Array.from([0x80 | 111, 0, 0, 0, 111])), { malformed: true });
});

test('encoded audio evidence separates padding from RED', () => {
	const frames = [
		{ data: redPayload().buffer, metadata: { mimeType: 'audio/red', payloadType: 63, sequenceNumber: 10 } },
		{ data: new Uint8Array().buffer, metadata: { mimeType: 'audio/red', payloadType: 63, sequenceNumber: 12 } },
		{ data: new Uint8Array().buffer, metadata: { mimeType: 'audio/red', payloadType: 63, sequenceNumber: 11 } },
		{ data: new Uint8Array().buffer, metadata: { mimeType: 'audio/red', payloadType: 63, sequenceNumber: 13 } },
	];
	const evidence = redEvidence();
	frames.forEach((frame) => observeRed(evidence, frame));
	const { _previous, ...observed } = evidence;
	assert.deepEqual(observed, {
		packets: 4, media_packets: 1, padding_packets: 3, red_packets: 4, redundant_packets: 1, redundant_blocks: 1,
		malformed_packets: 0, sequence_gaps: 1, duplicate_packets: 0, out_of_order_packets: 1,
		missing_sequence_numbers: 0, payload_types: { 63: 4 }, red_payload_types: { 111: 2 },
	});
});

// One 100 ms poll per wait, in ms.
const trace = (waits, target) => {
	const total = { jitterBufferDelay: 0, jitterBufferTargetDelay: 0, jitterBufferEmittedCount: 0 };
	return [{}, ...[0, ...waits].map((wait) => {
		total.jitterBufferEmittedCount += 4800;
		total.jitterBufferDelay += (4800 * wait) / 1000;
		total.jitterBufferTargetDelay += (4800 * target) / 1000;
		return { received: { ...total } };
	})];
};

test('buffer wait averages only the audio played between two snapshots', () => {
	const at = (jitterBufferDelay, jitterBufferEmittedCount) => ({ jitterBufferDelay, jitterBufferTargetDelay: 0, jitterBufferEmittedCount });
	assert.equal(bufferWait(at(100, 1000), at(148, 1480)).delay, 100);
	assert.equal(bufferWait(at(100, 1000), at(100, 1000)), undefined);
	assert.equal(bufferWait(undefined, at(100, 1000)), undefined);
	assert.deepEqual(bufferWaits(trace([20, 80, 20], 20)).map(Math.round), [20, 80, 20]);
});

test('playout settles once a full second runs at its target', () => {
	assert.equal(settled(trace(Array(5).fill(750), 750)), false);
	assert.equal(settled(trace(Array(12).fill(750), 750)), true);
	assert.equal(settled(trace(Array(12).fill(400), 750)), false);
});

const candidate = (address, port, protocol = 'udp', type = 'host') =>
	`a=candidate:1 1 ${protocol} 2122260223 ${address} ${port} typ ${type} generation 0`;

function speech({ order = '111 63', fmtp = OPUS, extra = [], mid = '0' } = {}) {
	return [
		`m=audio 9 UDP/TLS/RTP/SAVPF ${order}`, `a=mid:${mid}`,
		'a=rtpmap:111 opus/48000/2', 'a=rtcp-fb:111 transport-cc', `a=fmtp:111 ${fmtp}`,
		'a=rtpmap:63 red/48000/2', 'a=fmtp:63 111/111', ...extra, '',
	].join('\r\n');
}
const flags = (...descriptions) => (({ opus_fmtp, ...rest }) => rest)(features(...descriptions));

test('stock SDP offers RED without using it', () => {
	assert.deepEqual(flags(speech(), speech()), { red: false, inband_fec: true, dred: false, audio_nack: false });
	assert.deepEqual(features(speech(), speech()).opus_fmtp, { local: OPUS, remote: OPUS });
});

test('a feature needs both sides', () => {
	const tuned = requestNack(speech({ order: '63 111' }));
	assert.deepEqual(flags(tuned, tuned), { red: true, inband_fec: true, dred: false, audio_nack: true });
	assert.deepEqual(flags(tuned, speech({ order: '63 111', fmtp: 'minptime=10' })), { red: true, inband_fec: false, dred: false, audio_nack: false });
	assert.equal(flags(tuned, speech({ order: '111' })).red, false);
	assert.equal(flags(speech({ fmtp: 'useinbandfec=1;dred=100' }), speech({ fmtp: 'dred=100' })).dred, true);
});

test('the far end alone decides whether offered RED is used', () => {
	// LiveKit's client offers Opus first, and its SFU answers RED first with feedback on Opus alone.
	const nack = ['a=rtcp-fb:111 nack'];
	const [offer, answer] = [speech({ mid: '7', extra: nack }), speech({ mid: '7', order: '63 111', extra: nack })];
	const all = { red: true, inband_fec: true, dred: false, audio_nack: true };
	assert.deepEqual(flags(offer, answer), all);
	assert.equal(flags(answer, offer).red, false);
	// Other sections belong to other tracks.
	assert.deepEqual(flags(speech({ mid: '0' }) + offer, speech({ mid: '0' }) + answer, '7'), all);
	assert.throws(() => features(speech({ mid: '0' }) + offer, answer), /one media section/);
	assert.deepEqual(codecNames(idle + audioSection, '5'), ['red', 'opus']);
});

test('NACK is requested once per Opus and RED format on well-formed lines', () => {
	const once = requestNack(speech());
	assert.equal(once.match(/^a=rtcp-fb:(63|111) nack\r$/gm).length, 2);
	assert.ok(!once.includes('\r\r'));
	assert.equal(requestNack(once), once);
});

test('stereo and foreign media void the call', () => {
	assert.throws(() => features(speech({ fmtp: 'stereo=1' }), speech()), /stereo/);
	assert.throws(() => features(speech().replaceAll('opus/', 'pcmu/'), speech()), /Opus was not/);
	assert.throws(() => features(speech() + 'm=video 9 UDP/TLS/RTP/SAVPF 96\r\n', speech()), /one media section/);
	assert.throws(() => features(speech().replace('m=audio', 'm=video'), speech()), /one audio track/);
});

test('the peer candidate moves to the impairment endpoint and TCP is dropped', () => {
	const sdp = speech({ extra: [candidate('10.231.0.2', 5000), candidate('10.231.0.2', 9, 'tcp')] });
	const { sdp: routed, address } = pinCandidate(sdp, '10.231.0.2:6000');
	assert.equal(address, '10.231.0.2:6000');
	assert.ok(routed.includes(' 10.231.0.2 6000 typ host'));
	assert.ok(!routed.includes(' tcp '));
	assert.equal(pinCandidate(sdp).address, '10.231.0.2:5000');
});

test('any other way through is refused', () => {
	for (const bad of [
		[],
		[candidate('127.0.0.1', 5000)],
		[candidate('192.168.1.2', 5000)],
		[candidate('abc.local', 5000)],
		[candidate('10.231.0.2', 5000, 'udp', 'relay')],
		[candidate('10.231.0.2', 5000), candidate('10.231.0.2', 5001)],
	])
		assert.throws(() => pinCandidate(speech({ extra: bad })), /candidate/);
});
