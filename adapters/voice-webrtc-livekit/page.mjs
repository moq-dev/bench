// The browser half of one endpoint. LiveKit's client keeps its default options, except for the
// bitrate every Opus row shares.
import { recording } from './audio.mjs';
import { bufferWait, conversation, encodedBytes, features } from './webrtc-stats.mjs';
const { Room, RoomEvent, Track } = LivekitClient;
const BITRATE = 32_000;
const RATE = 48000;
const STEP = 480;

// Observe the connections LiveKit creates. The namespace reaches no STUN server.
const peers = [];
const waits = [];
globalThis.RTCPeerConnection = class extends RTCPeerConnection {
	constructor(config) {
		super({ ...config, iceServers: [] });
		peers.push(this);
		watch(this).catch(fail);
	}
	// The SDK requests stereo on its receive section even for mono tracks.
	// It signals this same object, so both sides see the mono default.
	setLocalDescription(description) {
		if (description?.sdp) description.sdp = description.sdp.replace(/;stereo=1\b/g, '');
		return super.setLocalDescription(description);
	}
};

// Record how long decoded audio waited in the jitter buffer, over each 100 ms of the call.
async function watch(peer) {
	for (let last; peer.connectionState !== 'closed'; await new Promise((resolve) => setTimeout(resolve, 100))) {
		const next = [...(await peer.getStats()).values()].find((s) => s.type === 'inbound-rtp');
		const wait = bufferWait(last, next);
		if (wait) waits.push(wait.delay);
		last = next;
	}
}

const blocks = [];
const heard = Promise.withResolvers();
let room;
// The caller's speaker. It reports how long it takes to play what the track processor taps.
let output;
let presentation;
let restarts = 0;
let pcm;
let speech;
let spoken;

// A live microphone: silence, except while speech plays. Each 10 ms block is
// handed over once its last sample has been captured.
async function microphone(track) {
	const writer = track.writable.getWriter();
	const start = performance.now();
	for (let i = 0; ; i++) {
		const at = start + i * 10;
		const wait = at + 10 - performance.now();
		if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
		const data = new Int16Array(STEP);
		if (speech) {
			speech.origin ??= at;
			// Two blocks make one 20 ms synthesized chunk.
			data.set(pcm.subarray(speech.sent, (speech.sent += STEP)));
			if (speech.sent % (2 * STEP) === 0) speech.handoffs.push(performance.now());
		}
		await writer.write(
			new AudioData({ format: 's16', sampleRate: RATE, numberOfChannels: 1, numberOfFrames: STEP, timestamp: Math.round(at * 1000), data }),
		);
		if (!speech) continue;
		if (speech.sent === 2 * STEP) speech.began.resolve({ origin: speech.origin, sent: speech.handoffs[0] });
		if (speech.sent >= pcm.length && speech.sent % (2 * STEP) === 0) {
			spoken.resolve(speech.handoffs);
			speech = undefined;
		}
	}
}

async function listen(track) {
	// Chromium decodes remote audio only while an element plays it.
	track.attach();
	const reader = new MediaStreamTrackProcessor({ track: track.mediaStreamTrack, maxBufferSize: 100 }).readable.getReader();
	for (;;) {
		const { value: frame, done } = await reader.read();
		if (done) return;
		if (frame.sampleRate !== RATE || frame.numberOfChannels !== 1)
			throw Error('unexpected decoded format ' + frame.sampleRate + '/' + frame.numberOfChannels);
		const pcm = new Int16Array(frame.numberOfFrames);
		frame.copyTo(pcm, { planeIndex: 0, format: 's16' });
		blocks.push({ time: performance.now(), timestamp: frame.timestamp, pcm });
		frame.close();
		heard.resolve();
	}
}

const fail = (error) => reportError(error instanceof Error ? error : Error(String(error)));

Object.assign(globalThis, {
	async join({ url, token, device, speaker }) {
		if (speaker) output = new AudioContext();
		room = new Room({ publishDefaults: { audioPreset: { maxBitrate: BITRATE } } });
		room.on(RoomEvent.TrackSubscribed, (track) => listen(track).catch(fail));
		// A resume restarts ICE. Reconnecting means a full rejoin.
		for (const event of [RoomEvent.SignalReconnecting, RoomEvent.Reconnecting]) room.on(event, () => restarts++);
		room.on(RoomEvent.Disconnected, (reason) => fail('room disconnected: ' + reason));
		const subscribed = new Promise((resolve) => room.once(RoomEvent.LocalTrackSubscribed, resolve));
		// The microphone is open before the call, so that a cold caller can talk through the join.
		const microphoneTrack = device ? undefined : new MediaStreamTrackGenerator({ kind: 'audio' });
		if (microphoneTrack) microphone(microphoneTrack).catch(fail);
		const dialed = performance.now();
		await room.connect(url, token);
		if (device) {
			await room.localParticipant.setMicrophoneEnabled(true);
		} else {
			await room.localParticipant.publishTrack(microphoneTrack, { source: Track.Source.Microphone });
		}
		const connected = performance.now() - dialed;
		await subscribed;
		return connected;
	},
	heard: () => heard.promise,
	// Finish local file I/O before dialing, even when the caller speaks immediately.
	async prepare() {
		const response = await fetch('speech');
		if (!response.ok) throw Error('speech download failed');
		pcm = new Int16Array((await response.arrayBuffer()).slice(44));
	},
	speak() {
		spoken = Promise.withResolvers();
		speech = { sent: 0, handoffs: [], began: Promise.withResolvers() };
		return speech.began.promise;
	},
	// Resolves with the time each synthesized chunk entered the track.
	spoken: () => spoken.promise,
	// Name what the live call negotiated and carried, in the runner's manifest fields.
	async observe() {
		const reports = await Promise.all(peers.map((peer) => peer.getStats()));
		const rows = (type) => reports.flatMap((stats) => [...stats.values()].filter((row) => row.type === type));
		const { sent, received, codec, hop } = conversation(reports.at(-1));
		const { currentLocalDescription: local, currentRemoteDescription: remote } = peers.at(-1);
		const { opus_fmtp, ...sdp_features } = features(local.sdp, remote.sdp, sent.mid);
		if (!waits.length) throw Error('jitter buffer wait was not observed');
		const settings = room.localParticipant.getTrackPublication(Track.Source.Microphone).track.mediaStreamTrack.getSettings();
		const { echoCancellation } = settings;
		return {
			transport: 'webrtc-udp', negotiated_codec: 'opus', codec: 'opus',
			// Capture rejects any other decoded format.
			sample_rate_hz: RATE, channels: 1,
			bitrate_bps: sent.targetBitrate,
			sdp_features, opus_fmtp,
			wire_codecs: [codec.send.wire, codec.receive.wire],
			hop,
			sent_bytes: encodedBytes(rows('outbound-rtp')),
			received_bytes: encodedBytes(rows('inbound-rtp')),
			// Stock Chromium has no latency cap or configured floor to read back, only the wait it chose.
			min_latency_ms: null,
			max_latency_ms: null,
			buffer_wait_ms: waits,
			presentation,
			reconnects: restarts,
			peer_connections: peers.length,
			aec_mode: echoCancellation ? 'browser-' + (echoCancellation === true ? 'default' : echoCancellation) : 'none',
			capture_settings: settings,
			versions: { 'livekit-client': LivekitClient.version },
		};
	},
	async record(origin) {
		if (output) {
			presentation = { audio_output_ms: output.outputLatency * 1000 };
			if (output.state !== 'running' || !(presentation.audio_output_ms > 0)) throw Error('unknown audio output latency');
		}
		const { audio, pcm } = recording(blocks, origin);
		const response = await fetch('capture', { method: 'POST', body: pcm });
		if (!response.ok) throw Error('capture upload failed');
		return audio.map((block) => ({ ...block, capture_ms: block.capture_ms + (presentation?.audio_output_ms ?? 0) }));
	},
});
