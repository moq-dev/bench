// Opus payload types in an audio description, with their formats and feedback.
function audio(sdp) {
	const lines = sdp.split(/\r?\n/);
	const media = lines.filter((line) => line.startsWith('m='));
	if (media.length !== 1 || !media[0].startsWith('m=audio ')) throw Error('expected one audio section');
	const payloads = media[0].split(' ').slice(3);
	const formats = {};
	for (const pt of payloads) formats[pt] = { name: '', fmtp: '', feedback: [] };
	for (const line of lines) {
		const [, key, pt, value] = line.match(/^a=(rtpmap|fmtp|rtcp-fb):(\d+) (.*)$/) ?? [];
		if (!formats[pt]) continue;
		if (key === 'rtpmap') formats[pt].name = value.toLowerCase();
		if (key === 'fmtp') formats[pt].fmtp = value;
		if (key === 'rtcp-fb') formats[pt].feedback.push(value);
	}
	return { first: payloads[0], formats };
}

function side(sdp) {
	const { first, formats } = audio(sdp);
	const [pt, opus] = Object.entries(formats).find(([, format]) => format.name.startsWith('opus/48000')) ?? [];
	if (!opus) throw Error('Opus was not negotiated');
	const params = new Map(opus.fmtp.split(';').map((item) => item.trim().split('=')));
	return {
		// RED is in use only when it is the preferred format and wraps Opus.
		red: formats[first].name.startsWith('red/48000') && formats[first].fmtp.split('/').every((item) => item === pt),
		inband_fec: params.get('useinbandfec') === '1',
		dred: [...params.keys()].some((key) => /(^|-)dred/.test(key)),
		audio_nack: formats[first].feedback.includes('nack'),
		stereo: params.get('stereo') === '1',
		fmtp: opus.fmtp,
	};
}

// A feature counts only when both descriptions carry it.
export function features(local, remote) {
	const [ours, theirs] = [side(local), side(remote)];
	const result = {};
	for (const key of ['red', 'inband_fec', 'dred', 'audio_nack']) result[key] = ours[key] && theirs[key];
	if (ours.stereo || theirs.stereo) throw Error('stereo Opus was negotiated');
	return { ...result, opus_fmtp: { local: ours.fmtp, remote: theirs.fmtp } };
}

// Chromium accepts generic NACK on audio but never offers it.
export function requestNack(sdp) {
	const { formats } = audio(sdp);
	return sdp.replace(/^a=rtpmap:(\d+) (?:opus|red)\/48000.*$/gm, (line, pt) =>
		formats[pt].feedback.includes('nack') ? line : `${line}\r\na=rtcp-fb:${pt} nack`);
}

// The media veth is the only route. Refuse any description that offers another
// way through, and point the peer's candidate at the impairment endpoint.
export function route(sdp, endpoint) {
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
