import assert from "node:assert/strict";

function socket({ address, port, protocol }) {
	assert.equal(protocol, "udp");
	assert(Number.isInteger(port) && port > 0 && port <= 65535);
	return address + ":" + port;
}

// Validate both BUNDLE transports and count payload at the input to the shaped link.
export function observations(legs, mode, listen, counters) {
	const pairs = {};
	for (const [name, { local, remote, media, tuple }] of Object.entries(legs)) {
		assert.equal(local.address, "127.0.0.1");
		if (local.relatedAddress) assert.equal(local.relatedAddress, "127.0.0.1");
		assert.equal(tuple.protocol, "udp");
		assert.equal(tuple.localAddress, "127.0.0.1");
		const pair = { local: socket(local), remote: socket(remote) };
		pairs[name] = pair;
		assert.equal(pair.local, tuple.remoteIp + ":" + tuple.remotePort);
		if (name === mode) {
			assert.equal(pair.remote, listen);
		} else {
			assert.equal(pair.remote, tuple.localAddress + ":" + tuple.localPort);
		}
		assert.equal(media.filter((s) => s.codec === "audio/opus").length, 1);
		const opus = media.find((s) => s.codec === "audio/opus");
		assert.equal(opus.clockRate, 48000, JSON.stringify(opus));
		assert.equal(opus.channels, 2, JSON.stringify(opus));
		assert(!/(^|;)\s*stereo=1(;|$)/i.test(opus.fmtp), JSON.stringify(opus));
		assert.equal(media.filter((s) => s.codec === "video/h264").length, name === "sender" ? 3 : 1);
		for (const stream of media) {
			assert(["audio/opus", "video/h264"].includes(stream.codec));
			assert.equal(stream.kind, stream.codec.split("/")[0]);
			if (stream.kind === "video") {
				assert.equal(stream.clockRate, 90000);
				assert.equal(stream.channels, undefined);
			}
			// A negotiated RID can remain dormant for the whole impaired run.
			if (name === "sender" && stream.kind === "video" && stream.frames === 0 && stream.bytes === 0)
				continue;
			assert(Number.isSafeInteger(stream.bytes) && stream.bytes > 0, JSON.stringify(stream));
			if (stream.kind === "video") {
				assert(Number.isSafeInteger(stream.frames) && stream.frames > 0, JSON.stringify(stream));
				assert(stream.backend?.trim(), JSON.stringify(stream));
			}
		}
	}
	const { sender, receiver } = legs;
	const layers = sender.media.filter((s) => s.kind === "video");
	assert(layers.every((s) => s.rid));
	assert.equal(new Set(layers.map((s) => s.rid)).size, 3);
	const active = layers.filter((s) => s.bytes > 0);
	assert(active.length > 0 && active.every((s) => s.backend === active[0].backend));
	assert.equal(counters.length, 2);
	assert(counters.every((n) => Number.isSafeInteger(n) && n > 0));
	const decoded = receiver.media.find((s) => s.kind === "video");
	const audio = receiver.media.find((s) => s.kind === "audio");
	return {
		adapter: "webrtc-mediasoup-sfu",
		mode,
		topology: "sfu",
		transport: "webrtc-" + legs[mode].remote.protocol,
		video_codec: decoded.codec.split("/")[1],
		audio_codec: audio.codec.split("/")[1],
		encoder: active[0].backend,
		decoder: decoded.backend,
		ice_pair: pairs[mode],
		legs,
		encoded_bytes:
			mode === "sender"
				? { up: sender.media.reduce((n, s) => n + s.bytes, 0) }
				: { down: counters[0] + counters[1] },
	};
}
