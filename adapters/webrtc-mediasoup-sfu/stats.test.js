import test from "node:test";
import assert from "node:assert/strict";
import { observations } from "./stats.js";

const listen = "127.0.0.2:1234";
function fixture(mode) {
	const legs = {};
	for (const name of ["sender", "receiver"]) {
		const shaped = name === mode;
		const media = [{ kind: "audio", codec: "audio/opus", clockRate: 48000, channels: 2, bytes: 5 }];
		for (const rid of name === "sender" ? ["a", "b", "c"] : ["d"]) {
			media.push({ kind: "video", codec: "video/h264", rid, clockRate: 90000, frames: 1, backend: "test", bytes: 10 });
		}
		legs[name] = {
			local: { address: "127.0.0.1", port: 1235, protocol: "udp" },
			remote: {
				address: shaped ? "127.0.0.2" : "127.0.0.1",
				port: shaped ? 1234 : 1236,
				protocol: "udp",
			},
			media,
			tuple: {
				localAddress: "127.0.0.1",
				localPort: 1236,
				remoteIp: "127.0.0.1",
				remotePort: 1235,
				protocol: "udp",
			},
		};
	}
	return legs;
}
for (const mode of ["sender", "receiver"]) {
	test(mode + " counts offered media before loss", () => {
		const result = observations(fixture(mode), mode, listen, [7, 22]);
		assert.deepEqual(result.encoded_bytes, mode === "sender" ? { up: 35 } : { down: 29 });
		assert.equal(result.ice_pair.remote, listen);
	});
	test(mode + " rejects bypass and incomplete evidence", () => {
		for (const corrupt of [
			(leg) => leg.remote.port++,
			(leg) => (leg.local.relatedAddress = "10.0.0.1"),
			(leg) => leg.tuple.remotePort++,
			(leg) => (leg.tuple.remoteIp = "10.0.0.1"),
			(leg) => (leg.media[0].channels = 1),
			(leg) => (leg.media[0].fmtp = "stereo=1"),
			(leg) => (leg.media[0].clockRate = 8000),
			(leg) => (leg.media[1].clockRate = 48000),
			(leg) => (leg.media[1].frames = 0),
			(leg) => (leg.local.protocol = "tcp"),
			(leg) => leg.media.pop(),
			(leg) => (leg.media[0].codec = "audio/pcmu"),
			(leg) => delete leg.media[0].bytes,
			(leg) => delete leg.media[1].backend,
		]) {
			const legs = fixture(mode);
			corrupt(legs[mode]);
			assert.throws(() => observations(legs, mode, listen, [7, 22]), assert.AssertionError);
		}
	});
}

test("congestion control can leave a negotiated video encoding unused", () => {
	const legs = fixture("sender");
	const layer = legs.sender.media[1];
	layer.bytes = 0;
	layer.frames = 0;
	delete layer.backend;
	const result = observations(legs, "sender", listen, [7, 22]);
	assert.equal(result.encoded_bytes.up, 25);
	assert.equal(result.encoder, "test");
	for (const video of legs.sender.media.slice(1)) {
		video.bytes = 0;
		video.frames = 0;
	}
	assert.throws(() => observations(legs, "sender", listen, [7, 22]), assert.AssertionError);
});
