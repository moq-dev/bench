// Read live WebRTC sessions, for every browser row: getStats() reports and the SDP behind them.

// LiveKit keeps its peer connections private. Observe their public stats and SDP.
export function liveKitPeers({ receiving, observe, iceServers }) {
	const peers = [];
	globalThis.RTCPeerConnection = class extends RTCPeerConnection {
		constructor(config) {
			super(iceServers ? { ...config, iceServers } : config);
			peers.push(this);
			observe?.(this);
		}
		setLocalDescription(description) {
			// The SDK adds stereo=1 on renegotiation even for mono publishers.
			// It signals this same object, so both ends see Opus's mono default.
			if (receiving && description?.sdp) description.sdp = description.sdp.replace(/;stereo=1\b/g, '');
			return super.setLocalDescription(description);
		}
	};
	return peers;
}

function check(condition, message, value) {
	if (!condition) throw Error(message + ' ' + JSON.stringify(value));
}

// Offered media counts each payload once, however often it is retransmitted.
const payload = (row) => (row.type === 'outbound-rtp' ? row.bytesSent - row.retransmittedBytesSent : row.bytesReceived);

// Sum the encoded payload of these RTP streams. A missing counter fails.
export function encodedBytes(rows) {
	const bytes = rows.reduce((sum, row) => sum + payload(row), 0);
	check(bytes > 0, 'missing RTP counters', rows);
	return bytes;
}

// Sum what an SFU's RTCP sender reports say it sent these receivers, before any loss.
export function reportedBytes(stats, rows) {
	const sent = rows.map((row) => stats.get(row.remoteId)?.bytesSent);
	check(sent.every((bytes) => bytes > 0), 'missing RTP sender counters', rows);
	return sent.reduce((sum, bytes) => sum + bytes);
}

// The ICE pair a transport selected, or undefined before it has one. A selected pair's own state
// drops to in-progress during every consent check, so it proves nothing.
function selected(stats, transport) {
	const pair = stats.get(transport?.selectedCandidatePairId);
	if (!pair) return;
	const local = stats.get(pair.localCandidateId);
	const remote = stats.get(pair.remoteCandidateId);
	check(local?.address && remote && local.protocol === remote.protocol, 'invalid ICE pair', { pair, local, remote });
	return {
		pair, local, remote,
		ends: {
			// ICE can report a mapped address. The related address is the bound socket.
			local: `${local.relatedAddress || local.address}:${local.relatedPort || local.port}`,
			// Chromium withholds the address of a remote it only knows by its checks.
			remote: remote.address ? `${remote.address}:${remote.port}` : null,
		},
	};
}

// The live path of the one transport that carries all of these RTP streams.
function route(stats, rows) {
	check(new Set(rows.map((row) => row.transportId)).size === 1, 'unbundled RTP', rows);
	const transport = stats.get(rows[0].transportId);
	check(['connected', 'completed'].includes(transport?.iceState) && transport.dtlsState === 'connected', 'disconnected transport', transport);
	const path = selected(stats, transport);
	check(path?.pair.nominated, 'no selected ICE pair', transport);
	return path;
}

const MIME = { audio: 'audio/opus', video: 'video/h264' };
const LIMITATIONS = ['bandwidth', 'cpu', 'none', 'other'];

function limitation(row) {
	const durations = row.qualityLimitationDurations;
	check(LIMITATIONS.every((key) => Number.isFinite(durations?.[key]) && durations[key] >= 0), 'missing quality limitation durations', row);
	check(LIMITATIONS.includes(row.qualityLimitationReason), 'missing quality limitation reason', row);
	return { quality_limitation_reason: row.qualityLimitationReason, quality_limitation_durations: durations };
}

function cpuLimitedPct(rows) {
	return Math.max(0, ...rows.map((row) => {
		const durations = row.qualityLimitationDurations;
		const total = LIMITATIONS.reduce((sum, key) => sum + durations[key], 0);
		return total ? 100 * durations.cpu / total : 0;
	}));
}

// Report one peer's H.264 and Opus. A simulcast sender passes its encodings, its descriptions, and its
// stats from the end of the clip, because Chromium forgets a layer's size about 5 s after its last frame.
export function media({ stats, sending, encodings, ended = stats, local, remote }) {
	const type = sending ? 'outbound-rtp' : 'inbound-rtp';
	// mediasoup probes for bandwidth on its own SSRC, which carries no media.
	const streams = [...stats.values()].filter((row) => row.type === type && row.mid !== 'probator');
	const audio = streams.filter((row) => row.kind === 'audio');
	const video = streams.filter((row) => row.kind === 'video');
	check(audio.length === 1 && video.length === (encodings?.length ?? 1), 'unexpected RTP streams', streams);

	// Bandwidth allocation can keep a negotiated layer dormant for the whole run.
	const active = streams.filter((row) => !(row.rid && row.framesSent === 0 && row.bytesSent === 0));
	const formats = {};
	for (const row of active) {
		const codec = stats.get(row.codecId);
		check(codec?.mimeType.toLowerCase() === MIME[row.kind] && payload(row) > 0, 'unexpected RTP', { row, codec });
		formats[row.kind] = codec;
	}
	check(!/(^|;)\s*stereo=1(;|$)/.test(formats.audio?.sdpFmtpLine), 'stereo Opus', formats.audio);
	const activeVideo = active.filter((row) => row.kind === 'video');
	const backends = activeVideo.map((row) => row.encoderImplementation ?? row.decoderImplementation);
	check(backends.length && backends.every(Boolean), 'missing video backend', streams);
	const path = route(stats, streams);
	check(path.ends.remote, 'withheld ICE remote', path);
	return {
		manifest: {
			transport: 'webrtc-' + path.local.protocol,
			video_codec: 'h264', audio_codec: 'opus',
			...(sending && {
				h264_profile: formats.video.sdpFmtpLine?.match(/(?:^|;)\s*profile-level-id=([\da-f]{6})\s*(?:;|$)/i)?.[1].toLowerCase(),
				audio_bitrate_bps: audio[0].targetBitrate,
				opus_mode: null,
			}),
			ice_pair: path.ends,
			[sending ? 'encoder' : 'decoder']: backends[0],
			...(sending && !encodings && limitation(video[0])),
			...(encodings && { simulcast: ladder({ stats, ended, video, encodings, local, remote }) }),
			...(sending && { cpu_limited_pct: cpuLimitedPct(activeVideo) }),
		},
		streams, active,
		raw: { streams, formats, pair: path.pair, local: path.local, remote: path.remote },
	};
}

// Read the offered ladder from the live sender and its negotiated descriptions.
function ladder({ stats, ended, video, encodings, local, remote }) {
	const [offer, answer] = [local, remote].map((sdp) => section(sdp, video[0].mid));
	const accepted = rids(answer, 'recv');
	return {
		encodings: encodings.map(({ rid, active, scaleResolutionDownBy, maxBitrate, maxFramerate }) => ({
			rid, active, scale_resolution_down_by: scaleResolutionDownBy, max_bitrate: maxBitrate, max_framerate: maxFramerate,
		})),
		sdp_rids: rids(offer, 'send').filter((rid) => accepted.includes(rid)),
		sdp_video_codecs: names(answer).filter((name) => !/^(rtx|red|ulpfec|flexfec.*)$/.test(name)),
		layers: video.map((row) => ({
			rid: row.rid,
			active: row.active,
			codec: stats.get(row.codecId)?.mimeType.toLowerCase(),
			encoder: row.encoderImplementation,
			frames_sent: row.framesSent,
			bytes_sent: payload(row),
			frame_width: ended.get(row.id)?.frameWidth,
			frame_height: ended.get(row.id)?.frameHeight,
			...limitation(row),
		})),
	};
}

// Reject a path that does not mirror the tuple mediasoup selected.
export function mirror({ transport, ice_pair }, tuple) {
	check(
		transport === 'webrtc-' + tuple.protocol &&
			ice_pair.local === tuple.remoteIp + ':' + tuple.remotePort &&
			ice_pair.remote === tuple.localAddress + ':' + tuple.localPort,
		'the SFU selected another path',
		{ transport, ice_pair, tuple },
	);
}

// Read back the playout floor from the live receivers. Browser WebRTC cannot cap the delay.
export function latencyBudget(receivers, min, max) {
	if (min === null && max === null) return {};
	const floors = receivers.map((receiver) => receiver.jitterBufferTarget).filter(Number.isFinite);
	return {
		latency_budget: {
			requested_min_ms: min, requested_max_ms: max,
			applied_min_ms: min !== null && floors.length ? Math.round(Math.max(...floors)) : null,
			applied_max_ms: null,
		},
	};
}

// Report one endpoint of an Opus call: a single bundled stream each way over UDP.
export function conversation(stats) {
	const only = (type) => {
		const found = [...stats.values()].filter((row) => row.type === type);
		check(found.length === 1 && found[0].kind === 'audio', 'expected one audio stream each way', found);
		return found[0];
	};
	const sent = only('outbound-rtp');
	const received = only('inbound-rtp');
	const path = route(stats, [sent, received]);
	check(path.local.protocol === 'udp', 'ICE left UDP', path);
	const [send, receive] = [sent, received].map((row) => {
		const wire = stats.get(row.codecId);
		const codec = primary(stats, wire);
		check(codec.mimeType.toLowerCase() === MIME.audio, 'unexpected codec', codec);
		const { mimeType, clockRate, channels, sdpFmtpLine } = codec;
		return { mimeType, clockRate, channels, sdpFmtpLine, wire: `${wire.mimeType} ${wire.sdpFmtpLine ?? ''}` };
	});
	return { sent, received, codec: { send, receive }, hop: path.ends };
}

// RED carries Opus blocks. Its fmtp names the payload type of each block.
function primary(stats, codec) {
	if (codec?.mimeType.toLowerCase() !== 'audio/red') return codec;
	const types = new Set(codec.sdpFmtpLine.split('/').map(Number));
	const inner = [...stats.values()].find((row) => row.type === 'codec' && types.has(row.payloadType) && row.transportId === codec.transportId);
	check(types.size === 1 && inner, 'unresolved RED payload', codec);
	return inner;
}

// The path a call uses right now, or undefined while it has none.
export function currentPath(stats) {
	const path = selected(stats, [...stats.values()].find((row) => row.type === 'transport'));
	if (!path) return;
	check(path.local.protocol === 'udp', 'ICE left UDP', path);
	return { ...path.ends, local_type: path.local.candidateType, remote_type: path.remote.candidateType };
}

// LiveKit logs every ICE pair it selects, including the caller's new address.
export function peerHistory(logs) {
	const peers = logs
		.filter((entry) => entry.msg === 'selected ICE candidate pair changed' && entry.participant === 'caller')
		.map(({ pair }) => pair.remoteAddress + ':' + pair.remotePort);
	return peers.filter((peer, i) => peer !== peers[i - 1]);
}

const TRACED = [
	'packetsSent', 'bytesSent', 'retransmittedPacketsSent', 'targetBitrate', 'framesEncoded', 'framesDecoded', 'framesDropped',
	'frameWidth', 'frameHeight', 'qpSum', 'qualityLimitationReason', 'packetsReceived', 'packetsLost', 'packetsDiscarded',
	'fecPacketsReceived', 'fecPacketsDiscarded', 'nackCount', 'retransmittedPacketsReceived', 'jitter', 'jitterBufferDelay',
	'jitterBufferTargetDelay', 'jitterBufferEmittedCount', 'totalSamplesReceived', 'concealedSamples', 'silentConcealedSamples',
	'insertedSamplesForDeceleration', 'removedSamplesForAcceleration',
];

// Snapshot the cumulative counters of each RTP stream under its given name, and the sender's estimate.
export function sample(stats, name) {
	const rows = [...stats.values()];
	const pair = stats.get(rows.find((row) => row.type === 'transport')?.selectedCandidatePairId);
	const point = { availableOutgoingBitrate: pair?.availableOutgoingBitrate, currentRoundTripTime: pair?.currentRoundTripTime };
	for (const row of rows) {
		if (row.type !== 'inbound-rtp' && row.type !== 'outbound-rtp') continue;
		point[name(row)] = Object.fromEntries(TRACED.filter((key) => row[key] !== undefined).map((key) => [key, row[key]]));
	}
	return point;
}

// Parse the payload of an RFC 2198 RED packet. The RTP header has already been
// removed by Chromium's encoded-audio transform, so an empty payload is the
// observable form of an RTP padding-only packet.
export function parseRed(data) {
	const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
	let offset = 0;
	const redundant = [];
	while (bytes[offset] !== undefined && bytes[offset] & 0x80) {
		if (bytes.length - offset < 4) return { malformed: true };
		const payloadType = bytes[offset] & 0x7f;
		const timestampOffset = (bytes[offset + 1] << 6) | (bytes[offset + 2] >> 2);
		const length = ((bytes[offset + 2] & 0x03) << 8) | bytes[offset + 3];
		redundant.push({ payload_type: payloadType, timestamp_offset: timestampOffset, length });
		offset += 4;
	}
	if (bytes.length <= offset) return { malformed: true };
	const primaryPayloadType = bytes[offset++] & 0x7f;
	let payloadOffset = offset;
	for (const block of redundant) {
		if (block.length <= 0 || payloadOffset + block.length > bytes.length) return { malformed: true };
		payloadOffset += block.length;
	}
	if (payloadOffset >= bytes.length) return { malformed: true };
	return {
		malformed: false,
		primary_payload_type: primaryPayloadType,
		redundant,
		primary_length: bytes.length - payloadOffset,
	};
}

export function redEvidence() {
	return {
		packets: 0, media_packets: 0, padding_packets: 0, red_packets: 0,
		redundant_packets: 0, redundant_blocks: 0, malformed_packets: 0,
		sequence_gaps: 0, duplicate_packets: 0, out_of_order_packets: 0,
		missing_sequence_numbers: 0, payload_types: {}, red_payload_types: {},
	};
}

export function observeRed(evidence, { metadata, data: raw }) {
	const data = new Uint8Array(raw);
	++evidence.packets;
	if (data.length) ++evidence.media_packets;
	else ++evidence.padding_packets;
	if (Number.isInteger(metadata.payloadType)) evidence.payload_types[metadata.payloadType] = (evidence.payload_types[metadata.payloadType] ?? 0) + 1;
	const sequence = metadata.sequenceNumber;
	if (Number.isInteger(sequence)) {
		if (evidence._previous !== undefined) {
			const delta = (sequence - evidence._previous + 65536) % 65536;
			if (delta === 0) ++evidence.duplicate_packets;
			else if (delta < 32768) {
				evidence.sequence_gaps += delta - 1;
				evidence._previous = sequence;
			}
			else ++evidence.out_of_order_packets;
		} else {
			evidence._previous = sequence;
		}
	} else ++evidence.missing_sequence_numbers;
	if (metadata.mimeType?.toLowerCase() !== 'audio/red') return evidence;
	++evidence.red_packets;
	if (!data.length) return evidence;
	const parsed = parseRed(data);
	if (parsed.malformed) {
		++evidence.malformed_packets;
		return evidence;
	}
	const count = (key) => { evidence.red_payload_types[key] = (evidence.red_payload_types[key] ?? 0) + 1; };
	count(parsed.primary_payload_type);
	const valid = parsed.redundant.length > 0 && parsed.redundant.every((block) => {
		count(block.payload_type);
		return block.payload_type === parsed.primary_payload_type && block.timestamp_offset > 0 && block.length > 0;
	});
	if (valid) {
		++evidence.redundant_packets;
		evidence.redundant_blocks += parsed.redundant.length;
	}
	return evidence;
}

// Inspect encoded audio frames without changing the media stream. This is the
// only place where the adapter looks at RED wire payloads. RTCRtpScriptTransform
// keeps the browser's normal decoder path and works on receiver streams without
// pausing the sender.
export function redMedia(receiver) {
	if (typeof RTCRtpScriptTransform !== 'function' || typeof Worker !== 'function')
		throw Error('Chromium does not expose encoded audio streams');
	const evidence = redEvidence();
	const source = `
		self.onrtctransform = ({ transformer }) => {
			const { readable, writable, options } = transformer;
			options.port.onmessage = ({ data }) => data.flush && options.port.postMessage({ flushed: true });
			options.port.start();
			readable.pipeThrough(new TransformStream({
				transform(frame, controller) {
					const data = new Uint8Array(frame.data).slice();
					options.port.postMessage({ metadata: frame.getMetadata(), data }, [data.buffer]);
					controller.enqueue(frame);
				},
			})).pipeTo(writable);
		};`;
	const worker = new Worker(URL.createObjectURL(new Blob([source], { type: 'text/javascript' })));
	const channel = new MessageChannel();
	const flushed = Promise.withResolvers();
	channel.port1.onmessage = ({ data }) => {
		if (data.error) evidence.error = data.error;
		else if (data.flushed) flushed.resolve();
		else observeRed(evidence, data);
	};
	channel.port1.start();
	channel.port2.start();
	receiver.transform = new RTCRtpScriptTransform(worker, { port: channel.port2 }, [channel.port2]);
	const result = (received) => {
		const { _previous, ...observed } = evidence;
		return {
		...observed,
		packets_received: received?.packetsReceived,
		packets_discarded: received?.packetsDiscarded,
		fec_packets_received: received?.fecPacketsReceived,
		fec_packets_discarded: received?.fecPacketsDiscarded,
		};
	};
	result.flush = () => {
		channel.port1.postMessage({ flush: true });
		return flushed.promise;
	};
	return result;
}

// Mean jitter buffer wait and target between two inbound-rtp snapshots, in ms.
export function bufferWait(last, next) {
	const emitted = next?.jitterBufferEmittedCount - last?.jitterBufferEmittedCount;
	if (!(emitted > 0)) return;
	const mean = (key) => (1000 * (next[key] - last[key])) / emitted;
	return { delay: mean('jitterBufferDelay'), target: mean('jitterBufferTargetDelay') };
}

export function bufferWaits(trace) {
	return trace.map((point, i) => bufferWait(trace[i - 1]?.received, point.received)?.delay).filter((delay) => delay !== undefined);
}

// Whether the last second of playout ran at the delay the buffer aims for.
export function settled(trace) {
	const recent = bufferWait(trace.at(-11)?.received, trace.at(-1)?.received);
	return recent !== undefined && Math.abs(recent.delay - recent.target) <= Math.max(20, recent.target / 20);
}

// One track's media section. An SDK may also negotiate idle ones for tracks it might receive.
function section(sdp, mid) {
	const found = sdp.split(/^(?=m=)/m).filter((media) => media.startsWith('m=')).filter((media) => mid === undefined || media.split(/\r?\n/).includes('a=mid:' + mid));
	check(found.length === 1, 'expected one media section', { mid, sdp });
	return found[0];
}

// A section's payload types in order of preference, with their formats and feedback.
function formats(media) {
	const types = media.match(/^m=\S+ \S+ \S+ (.*)/)[1].trim().split(' ');
	const found = new Map(types.map((pt) => [pt, { pt, name: '', fmtp: '', feedback: [] }]));
	for (const [, key, pt, value] of media.matchAll(/^a=(rtpmap|fmtp|rtcp-fb):(\d+) (.*?)\r?$/gm)) {
		const format = found.get(pt);
		if (!format) continue;
		if (key === 'rtpmap') format.name = value.toLowerCase();
		if (key === 'fmtp') format.fmtp = value;
		if (key === 'rtcp-fb') format.feedback.push(value);
	}
	return [...found.values()];
}

const names = (media) => [...new Set(formats(media).map(({ name }) => name.split('/')[0]))];

// Name one track's negotiated codecs in order of preference.
export const codecNames = (sdp, mid) => names(section(sdp, mid));

// RIDs a section lists in both its a=simulcast and a=rid lines.
function rids(media, direction) {
	const list = media.match(new RegExp(`^a=simulcast:.*?\\b${direction} (\\S+)`, 'm'))?.[1] ?? '';
	const known = new Set([...media.matchAll(new RegExp(`^a=rid:(\\S+) ${direction}\\b`, 'gm'))].map(([, rid]) => rid));
	// A leading ~ marks a paused layer, which no longer matches its a=rid line.
	return list.split(/[;,]/).filter((rid) => known.has(rid));
}

function speech(sdp, mid) {
	const media = section(sdp, mid);
	check(media.startsWith('m=audio '), 'expected one audio track', media);
	const [first, ...rest] = formats(media);
	const opus = [first, ...rest].find(({ name }) => name.startsWith('opus/48000'));
	check(opus, 'Opus was not negotiated', sdp);
	const params = new Map(opus.fmtp.split(';').map((item) => item.trim().split('=')));
	check(params.get('stereo') !== '1', 'stereo Opus was negotiated', opus);
	const red = (format) => format.name.startsWith('red/48000') && format.fmtp.split('/').every((pt) => pt === opus.pt);
	return {
		red: [first, ...rest].some(red),
		prefers_red: red(first),
		inband_fec: params.get('useinbandfec') === '1',
		dred: [...params.keys()].some((key) => /(^|-)dred/.test(key)),
		audio_nack: opus.feedback.includes('nack'),
		fmtp: opus.fmtp,
	};
}

// Name the audio features this end sends with. Each needs both descriptions, and RED is in use only
// when the other end also prefers it. Without a mid, the call must hold nothing but one audio track.
export function features(local, remote, mid) {
	const [ours, theirs] = [local, remote].map((sdp) => speech(sdp, mid));
	const both = (key) => ours[key] && theirs[key];
	return {
		red: both('red') && theirs.prefers_red,
		inband_fec: both('inband_fec'), dred: both('dred'), audio_nack: both('audio_nack'),
		opus_fmtp: { local: ours.fmtp, remote: theirs.fmtp },
	};
}

// Chromium accepts generic NACK on audio but never offers it.
export function requestNack(sdp) {
	const asked = new Set(formats(section(sdp)).filter(({ feedback }) => feedback.includes('nack')).map(({ pt }) => pt));
	return sdp.replace(/^a=rtpmap:(\d+) (?:opus|red)\/48000.*$/gm, (line, pt) => (asked.has(pt) ? line : `${line}\r\na=rtcp-fb:${pt} nack`));
}

// The media veth is the only route. Refuse any description that offers another
// way through, and point the peer's candidate at the impairment endpoint.
export function pinCandidate(sdp, endpoint) {
	const found = [];
	const result = sdp.split('\r\n').filter((line) => !line.startsWith('a=candidate:') || !/ tcp /i.test(line)).map((line) => {
		if (!line.startsWith('a=candidate:')) return line;
		const fields = line.split(' ');
		if (!/^10\.231\.0\.[123]$/.test(fields[4]) || fields[7] !== 'host') throw Error('unexpected ICE candidate ' + line);
		const [address, port] = (endpoint ?? `${fields[4]}:${fields[5]}`).split(':');
		fields.splice(4, 2, address, port);
		found.push(`${address}:${port}`);
		return fields.join(' ');
	});
	if (found.length !== 1) throw Error('expected one UDP host candidate, got ' + found.length);
	return { sdp: result.join('\r\n'), address: found[0] };
}
