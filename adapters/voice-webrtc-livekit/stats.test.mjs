import assert from 'node:assert/strict';
import test from 'node:test';
import { bufferWait, observations, peerHistory } from './stats.mjs';

function sample() {
	const stats = [
		{ id: 'T', type: 'transport', selectedCandidatePairId: 'P' },
		{ id: 'P', type: 'candidate-pair', state: 'in-progress', nominated: true, localCandidateId: 'L', remoteCandidateId: 'R' },
		{ id: 'L', type: 'local-candidate', address: '10.231.0.1', port: 4000, protocol: 'udp' },
		{ id: 'R', type: 'remote-candidate', address: '10.231.0.2', port: 5000, protocol: 'udp' },
		{ id: 'red', type: 'codec', mimeType: 'audio/red', payloadType: 63, sdpFmtpLine: '111/111', transportId: 'T' },
		{ id: 'opus', type: 'codec', mimeType: 'audio/opus', payloadType: 111, sdpFmtpLine: 'minptime=10', transportId: 'T' },
		{ id: 'O', type: 'outbound-rtp', kind: 'audio', transportId: 'T', codecId: 'red', bytesSent: 900, targetBitrate: 32000 },
		{ id: 'I', type: 'inbound-rtp', kind: 'audio', transportId: 'T', codecId: 'opus', bytesReceived: 700 },
	];
	const sdp = 'a=rtpmap:63 red/48000/2\r\na=fmtp:111 useinbandfec=1\r\na=rtcp-fb:111 nack\r\n';
	const report = { stats, local: sdp, remote: sdp, encodings: [{ maxBitrate: 32000 }] };
	return { reports: [report], waits: [30, 80], restarts: 0, formats: ['48000/1'], settings: {}, find: (id) => stats.find((s) => s.id === id) };
}
const BUDGET = 150;

test('RED resolves to the Opus it carries', () => {
	const seen = observations(sample(), BUDGET);
	assert.equal(seen.negotiated_codec, 'opus');
	assert.deepEqual(seen.hop, { local: '10.231.0.1:4000', remote: '10.231.0.2:5000' });
	assert.deepEqual(seen.sdp_features, { red: true, inband_fec: true, dred: false, audio_nack: true });
	assert.equal(seen.aec_mode, 'none');
	assert.deepEqual([seen.sent_bytes, seen.received_bytes, seen.channels], [900, 700, 1]);
});

test('bytes from a connection replaced by a full reconnect still count', () => {
	const live = sample();
	live.reports.unshift({ ...live.reports[0], stats: [{ type: 'outbound-rtp', bytesSent: 100 }] });
	assert.equal(observations(live, BUDGET).sent_bytes, 1000);
});

test('reject anything the runner must void', () => {
	const changes = {
		'ICE protocol': (s) => (s.find('R').protocol = 'tcp'),
		'selected ICE pair': (s) => (s.find('P').nominated = false),
		'codec mismatch': (s) => {
			s.reports[0].stats.push({ id: 'pcmu', type: 'codec', mimeType: 'audio/PCMU' });
			s.find('I').codecId = 'pcmu';
		},
		'not bundled': (s) => (s.find('I').transportId = 'other'),
		'one audio stream': (s) => (s.find('I').type = 'gone'),
		'jitter buffer wait': (s) => (s.waits = []),
		'capture format': (s) => s.formats.push('48000/2'),
	};
	for (const [reason, change] of Object.entries(changes)) {
		const live = sample();
		change(live);
		assert.throws(() => observations(live, BUDGET), new RegExp(reason));
	}
});

test('the budget is reported only while every buffer wait stayed within it', () => {
	assert.equal(observations(sample(), BUDGET).max_latency_ms, BUDGET);
	assert.equal(observations({ ...sample(), waits: [30, 150.4, 20] }, BUDGET).max_latency_ms, 151);
});

test('buffer wait averages only the audio played between two snapshots', () => {
	const at = (jitterBufferDelay, jitterBufferEmittedCount) => ({ jitterBufferDelay, jitterBufferEmittedCount });
	assert.equal(bufferWait(at(100, 1000), at(148, 1480)), 100);
	assert.equal(bufferWait(at(100, 1000), at(100, 1000)), undefined);
	assert.equal(bufferWait(undefined, at(100, 1000)), undefined);
});

test('peer history follows only the caller and collapses repeats', () => {
	const entry = (participant, remoteAddress, msg = 'selected ICE candidate pair changed') => ({ msg, participant, pair: { remoteAddress, remotePort: 9 } });
	const logs = [entry('agent', 'x'), entry('caller', 'a'), entry('caller', 'a'), entry('caller', 'b', 'other'), entry('caller', 'c')];
	assert.deepEqual(peerHistory(logs), ['a:9', 'c:9']);
});
