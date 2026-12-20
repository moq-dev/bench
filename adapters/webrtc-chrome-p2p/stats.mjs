export const codecs = { audio: 'audio/opus', video: 'video/H264' };

async function inspect(pc, type, counter) {
	const stats = await pc.getStats();
	const result = { bytes: 0 };
	let transportId;
	for (const row of stats.values()) {
		if (row.type !== type) continue;
		transportId ??= row.transportId;
		if (row.transportId !== transportId) throw Error('unbundled RTP');
		const mime = stats.get(row.codecId)?.mimeType;
		if (mime !== codecs[row.kind] || result[row.kind] || !(row[counter] > 0))
			throw Error('unexpected RTP ' + JSON.stringify(row));
		result[row.kind] = mime.split('/')[1].toLowerCase();
		result.bytes += row[counter];
		if (row.kind === 'video') {
			result.backend = row.encoderImplementation ?? row.decoderImplementation;
			const transport = stats.get(row.transportId);
			const pair = stats.get(transport.selectedCandidatePairId);
			const local = stats.get(pair.localCandidateId),
				remote = stats.get(pair.remoteCandidateId);
			if (
				pair.state !== 'succeeded' ||
				(local.relatedAddress ?? local.address) !== '127.0.0.1' ||
				local.protocol !== 'udp' ||
				remote.protocol !== local.protocol
			)
				throw Error('invalid ICE pair ' + JSON.stringify({ local, remote }));
			// ICE can report the shaper's mapped peer-reflexive address.
			// relatedAddress and relatedPort identify the underlying bound socket.
			result.pair = {
				local: (local.relatedAddress ?? local.address) + ':' + (local.relatedPort ?? local.port),
				remote: remote.address ? remote.address + ':' + remote.port : null,
				local_type: local.candidateType,
				remote_type: remote.candidateType,
			};
			result.size = [row.frameWidth, row.frameHeight];
			result.frames = row.framesEncoded ?? row.framesDecoded;
			result.limitation = row.qualityLimitationReason;
			result.transport = 'webrtc-' + local.protocol;
		}
	}
	if (!result.video || !result.audio || !result.backend)
		throw Error('missing stats ' + JSON.stringify(result));
	return result;
}

export async function observe(sender, receiver, mode, port, bound) {
	const tx = await inspect(sender, 'outbound-rtp', 'bytesSent');
	const rx = await inspect(receiver, 'inbound-rtp', 'bytesReceived');
	const sending = mode === 'sender';
	const client = sending ? tx : rx;
	const target = sending ? rx : tx;
	if (client.pair.remote !== '127.0.0.2:' + port || target.pair.local !== bound)
		throw Error('unexpected ICE route ' + JSON.stringify({ tx, rx }));
	return {
		adapter: 'webrtc-chrome-p2p',
		mode: sending ? 'sender' : 'receiver',
		topology: 'p2p',
		transport: client.transport,
		video_codec: tx.video,
		audio_codec: tx.audio,
		encoder: tx.backend,
		decoder: rx.backend,
		ice_pair: client.pair,
		target_pair: target.pair,
		last_decoded_size: rx.size,
		frames_encoded: tx.frames,
		frames_decoded: rx.frames,
		quality_limitation: tx.limitation,
		encoded_bytes: { [sending ? 'up' : 'down']: tx.bytes },
		received_bytes: rx.bytes,
	};
}

// Sample both ends together, including startup before the first encoded frame.
export async function sample(sender, receiver, elapsed_ms) {
	const [tx, rx] = await Promise.all([sender.getStats(), receiver.getStats()]);
	const rows = [...tx.values()];
	const pair = tx.get(rows.find((r) => r.type === 'transport')?.selectedCandidatePairId);
	const video = rows.find((r) => r.type === 'outbound-rtp' && r.kind === 'video');
	const feedback = rows.find((r) => r.type === 'remote-inbound-rtp' && r.kind === 'video');
	const result = {
		elapsed_ms,
		availableOutgoingBitrate: pair?.availableOutgoingBitrate,
		currentRoundTripTime: pair?.currentRoundTripTime,
		fractionLost: feedback?.fractionLost,
		targetBitrate: video?.targetBitrate,
		bytesSent: video?.bytesSent,
		framesEncoded: video?.framesEncoded,
		frameWidth: video?.frameWidth,
		frameHeight: video?.frameHeight,
		qualityLimitationReason: video?.qualityLimitationReason,
		qualityLimitationDurations: video?.qualityLimitationDurations,
	};
	for (const row of rx.values()) {
		if (row.type !== 'inbound-rtp') continue;
		const { framesDecoded, framesDropped, jitterBufferDelay, jitterBufferEmittedCount, packetsLost } =
			row;
		result[row.kind] = {
			framesDecoded,
			framesDropped,
			jitterBufferDelay,
			jitterBufferEmittedCount,
			packetsLost,
		};
	}
	return result;
}
