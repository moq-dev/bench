// The browser half of one endpoint. LiveKit's client keeps its default options, except for the
// bitrate every Opus row shares.
import { uploadVoiceCapture, voiceCapture, voiceSource } from './media.mjs';
import { bufferWait, conversation, encodedBytes, features, liveKitPeers } from './webrtc-stats.mjs';
const { Room, RoomEvent, Track } = LivekitClient;
const BITRATE = 32_000;
const RATE = 48000;

const waits = [];
const states = [];
const fail = (error) => reportError(error instanceof Error ? error : Error(String(error)));
// The Voice namespace reaches no STUN server.
const peers = liveKitPeers({ receiving: true, iceServers: [], observe: (peer) => {
		const stamp = () => states.push({ monotonic_ms: performance.timeOrigin + performance.now() + shift, state: peer.connectionState });
		peer.addEventListener('connectionstatechange', stamp);
		stamp();
		watch(peer).catch(fail);
	} });

// Record how long decoded audio waited in the jitter buffer, over each 100 ms of the call.
async function watch(peer) {
	for (let last; peer.connectionState !== 'closed'; await new Promise((resolve) => setTimeout(resolve, 100))) {
		const next = [...(await peer.getStats()).values()].find((s) => s.type === 'inbound-rtp');
		const wait = bufferWait(last, next);
		if (wait) waits.push(wait.delay);
		last = next;
	}
}

const heard = Promise.withResolvers();
let room;
// The caller's speaker. It reports how long it takes to play what the track processor taps.
let output;
let presentation;
let restarts = 0;
let input;
let shift;
const recorders = [];

function listen(track) {
	// Keep decoding while the SDK owns the element, including after a rejoin.
	track.attach();
	const recorder = voiceCapture(track.mediaStreamTrack);
	recorders.push(recorder);
	recorder.started.then(heard.resolve);
}

Object.assign(globalThis, {
	async join({ url, token, device, speaker }) {
		if (speaker) output = new AudioContext();
		room = new Room({ publishDefaults: { audioPreset: { maxBitrate: BITRATE } } });
		room.on(RoomEvent.TrackSubscribed, listen);
		// A resume restarts ICE. Reconnecting means a full rejoin.
		for (const event of [RoomEvent.SignalReconnecting, RoomEvent.Reconnecting]) room.on(event, () => restarts++);
		room.on(RoomEvent.Disconnected, (reason) => fail('room disconnected: ' + reason));
		const subscribed = new Promise((resolve) => room.once(RoomEvent.LocalTrackSubscribed, resolve));
		const dialed = performance.now();
		await room.connect(url, token);
		if (device) {
			await room.localParticipant.setMicrophoneEnabled(true);
		} else {
			await room.localParticipant.publishTrack(input.track, { source: Track.Source.Microphone });
		}
		const connected = performance.now() - dialed;
		await subscribed;
		return connected;
	},
	heard: () => heard.promise,
	// Prepare the microphone before a cold caller speaks and dials concurrently.
	async prepare({ device, offset }) {
		shift = offset - performance.timeOrigin;
		if (!device) input = await voiceSource();
	},
	async speak() {
		const { origin, handoff } = await input.play();
		return { origin: origin + shift, handoff: handoff + shift };
	},
	spoken: async () => (await input.handoffs).map((time) => time + shift),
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
			states,
			peer_connections: peers.length,
			aec_mode: echoCancellation ? 'browser-' + (echoCancellation === true ? 'default' : echoCancellation) : 'none',
			capture_settings: settings,
		};
	},
	async record(value, empty = false) {
		const origin_ms = typeof value === 'object' ? value.origin_ms : value;
		empty ||= typeof value === 'object' && value.empty;
		if (!recorders.length) throw Error('no remote audio track');
		const blocks = await Promise.all(recorders.map((recorder) => recorder.stop()));
		const upload = await uploadVoiceCapture(empty ? [] : blocks.flat(), origin_ms - shift, shift, output);
		presentation = upload.presentation;
		return upload.audio;
	},
});
