const codecs = { audio: 'audio/opus', video: 'video/h264' };
const repair = ['rtx', 'red', 'ulpfec', 'flexfec-03'];

function check(condition, message, value) {
	if (!condition) throw Error(message + ' ' + JSON.stringify(value));
}

const sections = (sdp, kind) => sdp.split(/^m=/m).filter((section) => section.startsWith(kind));
const matches = (text, pattern) => [...text.matchAll(pattern)].map(([, found]) => found);

// RIDs one description lists in both its a=simulcast and a=rid lines.
function rids(sdp, direction) {
	const [video] = sections(sdp, 'video');
	const [list = ''] = matches(video, RegExp(`^a=simulcast:${direction} (\\S+)`, 'gm'));
	const known = matches(video, RegExp(`^a=rid:(\\S+) ${direction}`, 'gm'));
	// A leading ~ marks a paused stream, which no longer matches its a=rid line.
	return list.split(';').filter((rid) => known.includes(rid));
}

// Read the offered ladder from the live sender and its negotiated descriptions.
function ladder(video, stats, local, remote, encodings) {
	const accepted = rids(remote, 'recv');
	return {
		encodings: encodings.map(({ rid, active, scaleResolutionDownBy }) => ({
			rid,
			active,
			scale_resolution_down_by: scaleResolutionDownBy,
		})),
		sdp_rids: rids(local, 'send').filter((rid) => accepted.includes(rid)),
		sdp_video_codecs: [
			...new Set(
				sections(remote, 'video')
					.flatMap((section) => matches(section, /^a=rtpmap:\d+ ([^/\s]+)/gm))
					.map((name) => name.toLowerCase())
					.filter((name) => !repair.includes(name)),
			),
		],
		layers: video.map((row) => ({
			rid: row.rid,
			active: row.active,
			codec: stats.get(row.codecId)?.mimeType.toLowerCase(),
			encoder: row.encoderImplementation,
			frames_sent: row.framesSent,
			bytes_sent: row.bytesSent,
			frame_width: row.frameWidth,
			frame_height: row.frameHeight,
			quality_limitation_reason: row.qualityLimitationReason,
			quality_limitation_durations: row.qualityLimitationDurations,
		})),
	};
}

// Report one peer's negotiated media and its ICE pair, which must mirror the SFU's tuple.
// Senders pass their encodings, and up when their uplink is the impaired leg.
export function observe({ stats, tuple, local, remote, encodings, up }) {
	const type = encodings ? 'outbound-rtp' : 'inbound-rtp';
	// mediasoup probes for bandwidth on its own SSRC, which carries no media.
	const rows = [...stats.values()].filter((row) => row.type === type && row.mid !== 'probator');
	const audio = rows.filter((row) => row.kind === 'audio');
	const video = rows.filter((row) => row.kind === 'video');
	check(audio.length === 1 && video.length === (encodings?.length ?? 1), 'unexpected RTP streams', rows);

	// Offered media counts each payload once, however often it is retransmitted.
	const payload = (row) => (encodings ? row.bytesSent - row.retransmittedBytesSent : row.bytesReceived);
	// Bandwidth allocation can keep a negotiated RID dormant for the whole run.
	const active = rows.filter((row) => !(row.rid && row.framesSent === 0 && row.bytesSent === 0));
	const formats = {};
	for (const row of active) {
		const codec = stats.get(row.codecId);
		check(codec?.mimeType.toLowerCase() === codecs[row.kind] && payload(row) > 0, 'unexpected RTP', { row, codec });
		formats[row.kind] = codec;
	}
	const opus = formats.audio;
	check(!/(^|;)\s*stereo=1(;|$)/.test(opus.sdpFmtpLine), 'stereo Opus', opus);
	const [picture] = active.filter((row) => row.kind === 'video');
	const backend = picture?.encoderImplementation ?? picture?.decoderImplementation;
	check(backend, 'missing video backend', rows);

	check(new Set(rows.map((row) => row.transportId)).size === 1, 'unbundled RTP', rows);
	const pair = stats.get(stats.get(picture.transportId).selectedCandidatePairId);
	const near = stats.get(pair?.localCandidateId);
	const far = stats.get(pair?.remoteCandidateId);
	// A selected pair's state drops to in-progress during every consent check.
	check(pair?.nominated && near?.address && far?.address, 'invalid ICE pair', { pair, near, far });
	const ice_pair = { local: near.address + ':' + near.port, remote: far.address + ':' + far.port };
	check(
		near.protocol === tuple.protocol && far.protocol === tuple.protocol &&
			ice_pair.local === tuple.remoteIp + ':' + tuple.remotePort &&
			ice_pair.remote === tuple.localAddress + ':' + tuple.localPort,
		'the SFU selected another path',
		{ ice_pair, tuple },
	);

	const name = (kind) => formats[kind].mimeType.split('/')[1].toLowerCase();
	return {
		transport: 'webrtc-' + near.protocol,
		video_codec: name('video'),
		audio_codec: name('audio'),
		ice_pair,
		...(encodings
			? { encoder: backend, simulcast: ladder(video, stats, local, remote, encodings) }
			: { decoder: backend }),
		...(up && { encoded_bytes: { up: active.reduce((sum, row) => sum + payload(row), 0) } }),
		[encodings ? 'sender' : 'receiver']: { rows, formats, pair, near, far, tuple },
	};
}
