// Turn live getStats() and SDP into the runner's manifest fields.
const find = (stats, type, test = () => true) => stats.filter((s) => s.type === type && test(s));

function features(local, remote) {
	const both = (pattern) => pattern.test(local) && pattern.test(remote);
	return {
		red: both(/^a=rtpmap:\d+ red\/48000/im),
		inband_fec: both(/^a=fmtp:\d+ .*\buseinbandfec=1\b/im),
		dred: both(/^a=(fmtp|rtpmap):\d+ .*\bdred\b/im),
		audio_nack: both(/^a=rtcp-fb:\d+ nack\s*$/im),
	};
}

// RED carries Opus blocks. Its fmtp names the payload type of each block.
function primary(stats, codec) {
	if (codec.mimeType.toLowerCase() !== 'audio/red') return codec;
	const types = new Set(codec.sdpFmtpLine.split('/').map(Number));
	const [inner] = find(stats, 'codec', (s) => types.has(s.payloadType) && s.transportId === codec.transportId);
	if (types.size !== 1 || !inner) throw Error('unresolved RED payload ' + codec.sdpFmtpLine);
	return inner;
}

// Mean jitter buffer wait between two inbound-rtp snapshots, in ms.
export function bufferWait(last, next) {
	const emitted = next?.jitterBufferEmittedCount - last?.jitterBufferEmittedCount;
	if (emitted > 0) return (1000 * (next.jitterBufferDelay - last.jitterBufferDelay)) / emitted;
}

// Stock Chromium has no latency bound to read back. A call that waited past the budget reports
// its longest wait instead, which the runner rejects.
export function maxLatency(waits, budget) {
	if (!waits.length) throw Error('jitter buffer wait was not observed');
	const longest = Math.max(...waits);
	return longest <= budget ? budget : Math.ceil(longest);
}

export function observations({ reports, waits, restarts, formats, settings }, budget) {
	const { stats, local, remote, encodings } = reports.at(-1);
	const byId = new Map(stats.map((s) => [s.id, s]));
	const [sent, ...extraSent] = find(stats, 'outbound-rtp');
	const [received, ...extraReceived] = find(stats, 'inbound-rtp');
	if (!sent || !received || extraSent.length || extraReceived.length || sent.kind !== 'audio' || received.kind !== 'audio')
		throw Error('expected one audio stream each way');
	const transport = byId.get(sent.transportId);
	if (!transport || received.transportId !== transport.id) throw Error('media is not bundled');
	const pair = byId.get(transport.selectedCandidatePairId);
	// A selected pair's state drops to in-progress during every consent check.
	if (!pair?.nominated) throw Error('no selected ICE pair');
	const [here, there] = [pair.localCandidateId, pair.remoteCandidateId].map((id) => byId.get(id));
	if (here.protocol !== 'udp' || there.protocol !== 'udp') throw Error('unexpected ICE protocol ' + here.protocol + '/' + there.protocol);
	const codecs = [sent, received].map((s) => byId.get(s.codecId));
	const names = new Set(codecs.map((codec) => primary(stats, codec).mimeType.toLowerCase()));
	if (names.size !== 1) throw Error('codec mismatch ' + [...names]);
	const name = [...names][0].split('/')[1];
	const [format, ...others] = formats;
	if (!format || others.length) throw Error('unstable capture format ' + formats);
	const [hz, channels] = format.split('/').map(Number);
	return {
		transport: 'webrtc-' + there.protocol,
		negotiated_codec: name,
		codec: name,
		sample_rate_hz: hz,
		channels,
		bitrate_bps: sent.targetBitrate ?? encodings[0]?.maxBitrate,
		sdp_features: features(local, remote),
		wire_codecs: codecs.map((c) => c.mimeType + ' ' + (c.sdpFmtpLine ?? '')),
		hop: { local: here.address + ':' + here.port, remote: there.address + ':' + there.port },
		sent_bytes: reports.reduce((sum, r) => sum + find(r.stats, 'outbound-rtp').reduce((n, s) => n + s.bytesSent, 0), 0),
		received_bytes: reports.reduce((sum, r) => sum + find(r.stats, 'inbound-rtp').reduce((n, s) => n + s.bytesReceived, 0), 0),
		max_latency_ms: maxLatency(waits, budget),
		buffer_wait_ms: waits,
		reconnects: restarts,
		peer_connections: reports.length,
		aec_mode: settings.echoCancellation ? 'browser-' + (settings.echoCancellation === true ? 'default' : settings.echoCancellation) : 'none',
		capture_settings: settings,
	};
}

// The SFU logs every ICE pair it selects, including the caller's new address.
export function peerHistory(logs) {
	const peers = logs
		.filter((entry) => entry.msg === 'selected ICE candidate pair changed' && entry.participant === 'caller')
		.map(({ pair }) => pair.remoteAddress + ':' + pair.remotePort);
	return peers.filter((peer, i) => peer !== peers[i - 1]);
}
