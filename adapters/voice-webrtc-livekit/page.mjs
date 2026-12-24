// The browser half of one endpoint. LiveKit's client keeps its default options, except for the
// bitrate every Opus row shares.
import { recording } from './audio.mjs';
import { bufferWait } from './stats.mjs';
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
		if (wait !== undefined) waits.push(wait);
		last = next;
	}
}

const blocks = [];
const heard = Promise.withResolvers();
const formats = new Set();
let room;
// The caller's speaker. It reports how long it takes to play what the track processor taps.
let output;
let presentation;
let restarts = 0;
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
			if (speech.sent % (2 * STEP) === 0) speech.handoffs.push(performance.now());
			data.set(speech.pcm.subarray(speech.sent, (speech.sent += STEP)));
		}
		await writer.write(
			new AudioData({ format: 's16', sampleRate: RATE, numberOfChannels: 1, numberOfFrames: STEP, timestamp: Math.round(at * 1000), data }),
		);
		if (!speech) continue;
		if (speech.sent === STEP) speech.began.resolve({ origin: speech.origin, sent: speech.handoffs[0] });
		if (speech.sent >= speech.pcm.length) {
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
		const format = frame.sampleRate + '/' + frame.numberOfChannels;
		formats.add(format);
		if (format !== RATE + '/1') throw Error('unexpected decoded format ' + format);
		const pcm = new Int16Array(frame.numberOfFrames);
		frame.copyTo(pcm, { planeIndex: 0, format: 's16' });
		blocks.push({ time: performance.now(), timestamp: frame.timestamp, pcm });
		frame.close();
		heard.resolve();
	}
}

const fail = (error) => reportError(error instanceof Error ? error : Error(String(error)));

globalThis.voice = {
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
	// Resolves once the first block is written, with when it entered the track.
	async speak() {
		const pcm = new Int16Array((await (await fetch('speech')).arrayBuffer()).slice(44));
		spoken = Promise.withResolvers();
		speech = { pcm, sent: 0, handoffs: [], began: Promise.withResolvers() };
		return speech.began.promise;
	},
	// Resolves with the time each synthesized chunk entered the track.
	spoken: () => spoken.promise,
	async observe() {
		const reports = [];
		for (const peer of peers) {
			const encodings = peer.getSenders().filter((s) => s.track?.kind === 'audio').map((s) => s.getParameters().encodings[0]);
			reports.push({
				stats: [...(await peer.getStats()).values()],
				local: peer.currentLocalDescription?.sdp,
				remote: peer.currentRemoteDescription?.sdp,
				encodings,
			});
		}
		const publication = room.localParticipant.getTrackPublication(Track.Source.Microphone);
		return { reports, waits, presentation, restarts, formats: [...formats], settings: publication.track.mediaStreamTrack.getSettings() };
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
};
