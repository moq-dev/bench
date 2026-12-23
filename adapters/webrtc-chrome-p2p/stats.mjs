export const codecs = { audio: 'audio/opus', video: 'video/H264' };

// Report one peer's negotiated media and selected ICE pair from getStats().
export async function observe(pc, sending) {
	const stats = await pc.getStats();
	const type = sending ? 'outbound-rtp' : 'inbound-rtp';
	// Offered media counts each payload once, however often it is retransmitted.
	const payload = (row) => (sending ? row.bytesSent - row.retransmittedBytesSent : row.bytesReceived);
	const streams = {};
	const formats = {};
	for (const row of stats.values()) {
		if (row.type !== type) continue;
		const codec = stats.get(row.codecId);
		if (codec?.mimeType !== codecs[row.kind] || streams[row.kind] || !(payload(row) > 0))
			throw Error('unexpected RTP ' + JSON.stringify({ row, codec }));
		streams[row.kind] = row;
		formats[row.kind] = codec;
	}
	const { video, audio } = streams;
	const backend = video?.encoderImplementation ?? video?.decoderImplementation;
	if (!audio || !backend) throw Error('missing stats ' + JSON.stringify(streams));
	if (video.transportId !== audio.transportId) throw Error('unbundled RTP');
	const pair = stats.get(stats.get(video.transportId).selectedCandidatePairId);
	const local = stats.get(pair?.localCandidateId);
	const remote = stats.get(pair?.remoteCandidateId);
	// A selected pair's state drops to in-progress during every consent check.
	if (!pair?.nominated || !local?.address || !remote?.address || local.protocol !== remote.protocol)
		throw Error('invalid ICE pair ' + JSON.stringify({ pair, local, remote }));
	const name = (kind) => formats[kind].mimeType.split('/')[1].toLowerCase();
	return {
		transport: 'webrtc-' + local.protocol,
		video_codec: name('video'),
		audio_codec: name('audio'),
		ice_pair: { local: local.address + ':' + local.port, remote: remote.address + ':' + remote.port },
		backend,
		bytes: payload(video) + payload(audio),
		raw: { streams, formats, pair, local, remote },
	};
}

const traced = [
	'targetBitrate', 'bytesSent', 'framesEncoded', 'framesDecoded', 'framesDropped', 'frameWidth', 'frameHeight',
	'qpSum', 'qualityLimitationReason', 'packetsLost', 'jitterBufferDelay', 'jitterBufferTargetDelay',
	'jitterBufferEmittedCount', 'concealedSamples', 'insertedSamplesForDeceleration', 'removedSamplesForAcceleration',
];

// Sample one peer's adaptation, including startup before the first frame.
export async function sample(pc, elapsed_ms) {
	const stats = await pc.getStats();
	const rows = [...stats.values()];
	const pair = stats.get(rows.find((row) => row.type === 'transport')?.selectedCandidatePairId);
	const result = {
		elapsed_ms,
		availableOutgoingBitrate: pair?.availableOutgoingBitrate,
		currentRoundTripTime: pair?.currentRoundTripTime,
	};
	for (const row of rows) {
		if (row.type !== 'inbound-rtp' && row.type !== 'outbound-rtp') continue;
		result[row.kind] = Object.fromEntries(traced.filter((name) => name in row).map((name) => [name, row[name]]));
	}
	return result;
}
