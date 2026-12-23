// Read one endpoint's live media session from getStats().
export async function observe(pc) {
	const stats = await pc.getStats();
	const rows = [...stats.values()];
	const only = (type) => {
		const found = rows.filter((row) => row.type === type);
		if (found.length !== 1) throw Error(`expected one ${type}, got ${found.length}`);
		return found[0];
	};
	const sent = only('outbound-rtp');
	const received = only('inbound-rtp');
	const codec = {};
	for (const [key, row] of [['send', sent], ['receive', received]]) {
		const { mimeType, clockRate, channels, sdpFmtpLine } = stats.get(row.codecId) ?? {};
		codec[key] = { mimeType, clockRate, channels, sdpFmtpLine };
	}
	const pair = selected(stats);
	if (!pair) throw Error('no selected ICE pair');
	return { sent, received, codec, pair };
}

// ICE can report a mapped address. The related address is the bound socket.
export function selected(stats) {
	const transport = [...stats.values()].find((row) => row.type === 'transport');
	const pair = stats.get(transport?.selectedCandidatePairId);
	if (!pair) return;
	const local = stats.get(pair.localCandidateId);
	const remote = stats.get(pair.remoteCandidateId);
	if (local.protocol !== 'udp' || remote.protocol !== 'udp') throw Error('ICE left UDP');
	return {
		local: `${local.relatedAddress || local.address}:${local.relatedPort || local.port}`,
		// Chromium withholds the address of a remote it only knows by its checks.
		remote: remote.address ? `${remote.address}:${remote.port}` : null,
		local_type: local.candidateType,
		remote_type: remote.candidateType,
	};
}

const TRACE = {
	'outbound-rtp': ['packetsSent', 'bytesSent', 'retransmittedPacketsSent', 'nackCount', 'targetBitrate'],
	'inbound-rtp': [
		'packetsReceived', 'packetsLost', 'packetsDiscarded', 'fecPacketsReceived', 'fecPacketsDiscarded',
		'nackCount', 'retransmittedPacketsReceived', 'jitter', 'jitterBufferDelay', 'jitterBufferTargetDelay',
		'jitterBufferEmittedCount', 'totalSamplesReceived', 'concealedSamples', 'silentConcealedSamples',
		'insertedSamplesForDeceleration', 'removedSamplesForAcceleration',
	],
};

// One cumulative counter snapshot of both directions at this endpoint.
export function sample(stats) {
	const point = {};
	for (const row of stats.values()) {
		if (!TRACE[row.type]) continue;
		const kept = TRACE[row.type].filter((key) => row[key] !== undefined).map((key) => [key, row[key]]);
		point[row.type === 'outbound-rtp' ? 'sent' : 'received'] = Object.fromEntries(kept);
	}
	return point;
}

// Mean jitter buffer wait and target between two trace points, in ms.
function wait(a, b) {
	const emitted = b?.received?.jitterBufferEmittedCount - a?.received?.jitterBufferEmittedCount;
	if (!(emitted > 0)) return;
	const mean = (key) => (1000 * (b.received[key] - a.received[key])) / emitted;
	return { delay: mean('jitterBufferDelay'), target: mean('jitterBufferTargetDelay') };
}

export function playoutDelays(trace) {
	return trace.map((point, i) => wait(trace[i - 1], point)?.delay).filter((delay) => delay !== undefined);
}

// Whether the last second of playout ran at the delay the buffer aims for.
export function settled(trace) {
	const recent = wait(trace.at(-11), trace.at(-1));
	return recent !== undefined && Math.abs(recent.delay - recent.target) <= Math.max(20, recent.target / 20);
}
