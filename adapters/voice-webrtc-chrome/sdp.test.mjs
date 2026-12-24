import assert from 'node:assert/strict';
import test from 'node:test';
import { features, requestNack, route } from './sdp.mjs';

const candidate = (address, port, protocol = 'udp', type = 'host') =>
	`a=candidate:1 1 ${protocol} 2122260223 ${address} ${port} typ ${type} generation 0`;

function describe({ order = '111 63', fmtp = 'minptime=10;useinbandfec=1', candidates = [] } = {}) {
	return [
		'v=0', `m=audio 9 UDP/TLS/RTP/SAVPF ${order}`,
		'a=rtpmap:111 opus/48000/2', 'a=rtcp-fb:111 transport-cc', `a=fmtp:111 ${fmtp}`,
		'a=rtpmap:63 red/48000/2', 'a=fmtp:63 111/111', ...candidates, '',
	].join('\r\n');
}

test('stock SDP offers RED without using it', () => {
	const { opus_fmtp, ...flags } = features(describe(), describe());
	assert.deepEqual(flags, { red: false, inband_fec: true, dred: false, audio_nack: false });
	assert.equal(opus_fmtp.local, 'minptime=10;useinbandfec=1');
});

test('a feature needs both sides', () => {
	const tuned = requestNack(describe({ order: '63 111' }));
	assert.equal(features(tuned, tuned).red, true);
	assert.equal(features(tuned, tuned).audio_nack, true);
	const plain = describe({ order: '63 111', fmtp: 'minptime=10' });
	assert.deepEqual(
		{ ...features(tuned, plain), opus_fmtp: undefined },
		{ red: true, inband_fec: false, dred: false, audio_nack: false, opus_fmtp: undefined },
	);
	assert.equal(features(describe({ fmtp: 'useinbandfec=1;dred=100' }), describe({ fmtp: 'dred=100' })).dred, true);
});

test('NACK is requested once per Opus and RED format on well-formed lines', () => {
	const once = requestNack(describe());
	assert.equal(once.match(/^a=rtcp-fb:(63|111) nack\r$/gm).length, 2);
	assert.ok(!once.includes('\r\r'));
	assert.equal(requestNack(once), once);
});

test('stereo and foreign media void the call', () => {
	assert.throws(() => features(describe({ fmtp: 'stereo=1' }), describe()), /stereo/);
	assert.throws(() => features(describe().replaceAll('opus/', 'pcmu/'), describe()), /Opus was not/);
	assert.throws(() => features(describe() + 'm=video 9 UDP/TLS/RTP/SAVPF 96\r\n', describe()), /one audio/);
});

test('the peer candidate moves to the impairment endpoint and TCP is dropped', () => {
	const sdp = describe({ candidates: [candidate('10.231.0.2', 5000), candidate('10.231.0.2', 9, 'tcp')] });
	const { sdp: routed, address } = route(sdp, '10.231.0.2:6000');
	assert.equal(address, '10.231.0.2:6000');
	assert.ok(routed.includes(' 10.231.0.2 6000 typ host'));
	assert.ok(!routed.includes(' tcp '));
	assert.equal(route(sdp).address, '10.231.0.2:5000');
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
		assert.throws(() => route(describe({ candidates: bad })), /candidate/);
});
