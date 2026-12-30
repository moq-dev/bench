// The browser half of one endpoint. LiveKit's client keeps its default options, except for the
// bitrate every Opus row shares.
import { uploadVoiceCapture, voiceCapture, voiceSource } from './media.mjs';
import { bufferWait, conversation, encodedBytes, features, liveKitPeers } from './webrtc-stats.mjs';
const { Room, RoomEvent, Track } = LivekitClient;
const BITRATE = 32_000;
const RATE = 48000;

const waits = [];
const fail = (error) => reportError(error instanceof Error ? error : Error(String(error)));
// The Voice namespace reaches no STUN server.
const peers = liveKitPeers({ receiving: true, iceServers: [], observe: (peer) => watch(peer).catch(fail) });

// Record how long decoded audio waited in the jitter buffer, over each 100 ms of the call.
async function watch(peer) {
	for (let last; peer.connectionState !== 'closed'; await new Promise((resolve) => setTimeout(resolve, 100))) {
		const stats = await peer.getStats();
		const rows = [...stats.values()];
		if (epoch >= 4 && rows.some((s) => s.type === 'transport' && s.dtlsState === 'connected' && ['connected', 'completed'].includes(s.iceState))
			&& ['inbound-rtp', 'outbound-rtp'].every((type) => rows.some((s) => s.type === type))) alive = { peer, stats };
		const next = rows.find((s) => s.type === 'inbound-rtp');
		const wait = bufferWait(last, next);
		if (wait) waits.push(wait.delay);
		last = next;
	}
}

const heard = Promise.withResolvers();
let room;
let epoch;
// The last live path's peer and stats. A dead one no longer names its route, and a rejoin replaces the peer.
let alive;
// When the SDK noticed that its session broke, and whether it gave up on it.
let interrupted = null;
let disconnected;
let microphone;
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
		for (const event of [RoomEvent.SignalReconnecting, RoomEvent.Reconnecting]) room.on(event, () => {
			restarts++;
			interrupted ??= performance.now() + shift;
		});
		room.on(RoomEvent.Disconnected, (reason) => {
			// From epoch 4 on, an SDK that stops trying to recover leaves an outage to grade.
			if (epoch >= 4 && interrupted !== null) disconnected = String(reason);
			else fail('room disconnected: ' + reason);
		});
		const subscribed = new Promise((resolve) => room.once(RoomEvent.LocalTrackSubscribed, resolve));
		const dialed = performance.now();
		await room.connect(url, token);
		if (device) {
			await room.localParticipant.setMicrophoneEnabled(true);
		} else {
			await room.localParticipant.publishTrack(input.track, { source: Track.Source.Microphone });
		}
		const connected = performance.now() - dialed;
		microphone = room.localParticipant.getTrackPublication(Track.Source.Microphone).track.mediaStreamTrack;
		await subscribed;
		return connected;
	},
	heard: () => heard.promise,
	// Prepare the microphone before a cold caller speaks and dials concurrently.
	async prepare({ device, offset, epoch: number }) {
		epoch = number;
		shift = offset - performance.timeOrigin;
		if (!device) input = await voiceSource();
	},
	async speak() {
		const { origin, handoff } = await input.play();
		return { origin: origin + shift, handoff: handoff + shift };
	},
	spoken: async () => (await input.handoffs).map((time) => time + shift),
	disconnected: () => disconnected ?? null,
	// Name what the live call negotiated and carried, in the runner's manifest fields.
	async observe(outage) {
		if (disconnected !== undefined && !outage) throw Error('room disconnected: ' + disconnected);
		const reports = await Promise.all(peers.map((peer) => peer.getStats()));
		const rows = (type) => reports.flatMap((stats) => [...stats.values()].filter((row) => row.type === type));
		const { sent, received, codec, hop } = conversation(outage ? alive.stats : reports.at(-1));
		const { currentLocalDescription: local, currentRemoteDescription: remote } = outage ? alive.peer : peers.at(-1);
		const { opus_fmtp, ...sdp_features } = features(local.sdp, remote.sdp, sent.mid);
		if (!waits.length) throw Error('jitter buffer wait was not observed');
		const settings = microphone.getSettings();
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
			...(epoch >= 4 && { rebind_detected_monotonic_ms: interrupted }),
			peer_connections: peers.length,
			aec_mode: echoCancellation ? 'browser-' + (echoCancellation === true ? 'default' : echoCancellation) : 'none',
			capture_settings: settings,
		};
	},
	// Without a reply there is only the silence that the track plays until one, which is no capture of it.
	async record({ origin: origin_ms, outage = false }) {
		if (!recorders.length) throw Error('no remote audio track');
		const blocks = await Promise.all(recorders.map((recorder) => recorder.stop()));
		const upload = await uploadVoiceCapture(outage ? [] : blocks.flat(), origin_ms - shift, shift, output);
		presentation = upload.presentation;
		return upload.audio;
	},
});
