import { capture, monotonic, source } from './media.mjs';
import { codecs, observe, sample } from './stats.mjs';

async function request(path, options) {
	const response = await fetch(path, options);
	if (!response.ok) throw Error(path + ': ' + response.status);
	return response;
}

// Signal through files the other role can read. Reading waits for the file.
const read = async (name) => (await request('control/' + name)).json();
const publish = (name, value) => request('control/' + name, { method: 'POST', body: JSON.stringify(value) });

const { role, mode, min_latency_ms: minLatencyMs, max_latency_ms: maxLatencyMs } = await (await request('config')).json();
const offering = role === 'impaired';
const sending = offering === (mode === 'sender');
const TAIL_MS = 6000;
const pc = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });

const connected = new Promise((resolve, reject) => {
	pc.onconnectionstatechange = () => {
		if (pc.connectionState === 'connected') resolve();
		if (pc.connectionState === 'failed') reject(Error('ICE failed'));
	};
});

// Exchange complete descriptions so signaling never trickles.
async function describe(description) {
	const gathered = new Promise((resolve) => {
		pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && resolve();
	});
	await pc.setLocalDescription(description);
	await gathered;
	await publish(description.type, pc.localDescription);
}

async function negotiate(stream) {
	if (!offering) await pc.setRemoteDescription(await read('offer'));
	if (sending) for (const track of stream.getTracks()) pc.addTrack(track, stream);
	else if (offering) for (const kind in codecs) pc.addTransceiver(kind, { direction: 'recvonly' });
	for (const transceiver of pc.getTransceivers()) {
		const { kind } = transceiver.receiver.track;
		const { codecs: known } = (sending ? RTCRtpSender : RTCRtpReceiver).getCapabilities(kind);
		const keep =
			kind === 'video'
				? new Set([codecs.video, 'video/rtx', 'video/red', 'video/ulpfec', 'video/flexfec-03'])
				: new Set([codecs.audio, 'audio/red']);
		transceiver.setCodecPreferences(known.filter(({ mimeType }) => keep.has(mimeType)));
	}
	await describe(await (offering ? pc.createOffer() : pc.createAnswer()));
	if (offering) await pc.setRemoteDescription(await read('answer'));
}

async function send(input, offset) {
	await connected;
	// Both ends must finish DTLS and attach capture, or early media is lost.
	await read('receiving');
	const { origin, finished } = await input.play();
	await publish('origin', { origin_ms: origin + offset });
	await finished;
	await publish('sent', {});
	// Keep answering NACKs until the receiver has drained.
	await read('received');
}

async function receive(offset) {
	const output = await capture();
	const appliedFloors = [];
	for (const receiver of pc.getReceivers()) {
		if (minLatencyMs != null) {
			receiver.jitterBufferTarget = minLatencyMs;
			appliedFloors.push(receiver.jitterBufferTarget);
		}
		output.attach(receiver.track);
	}
	await connected;
	await publish('receiving', {});
	await read('sent');
	// Include delayed playout beyond the longest epoch-1 queue (up to 5.2 s on cellular-deep).
	await new Promise((resolve) => setTimeout(resolve, TAIL_MS + (minLatencyMs ?? 0)));
	const { origin_ms } = await read('origin');
	const captured = await output.stop(origin_ms, offset);
	const appliedMin = appliedFloors.length ? Math.round(Math.max(...pc.getReceivers().map((r) => r.jitterBufferTarget ?? 0))) : null;
	return { ...captured, appliedMin };
}

async function run() {
	// Reveal host candidates without keeping any fake device active during playback.
	const permission = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
	for (const track of permission.getTracks()) track.stop();
	const offset = await monotonic();
	const input = sending && (await source());
	await negotiate(input?.stream);

	const trace = [];
	const start = performance.now();
	const timer = setInterval(() => trace.push(sample(pc, performance.now() - start)), 500);
	const captured = await (sending ? send(input, offset) : receive(offset));
	clearInterval(timer);

	// This Chromium build redacts codec implementations without an active
	// device. Read them after capture, without sending the permission track.
	const unlock = await navigator.mediaDevices.getUserMedia({ audio: true });
	const { backend, bytes, raw, ...observed } = await observe(pc, sending);
	for (const track of unlock.getTracks()) track.stop();
	Object.assign(
		observed,
		sending
			? { encoder: backend, encoded_bytes: { [offering ? 'up' : 'down']: bytes } }
			: { decoder: backend, received_bytes: bytes },
		{ [sending ? 'sender' : 'receiver']: { ...raw, trace: await Promise.all(trace), presentation: captured?.presentation } },
	);
	if (!sending && (minLatencyMs != null || maxLatencyMs != null)) {
		// Browser WebRTC exposes jitterBufferTarget (floor only) and cannot cap max latency.
		observed.latency_budget = {
			requested_min_ms: minLatencyMs ?? null,
			requested_max_ms: maxLatencyMs ?? null,
			applied_min_ms: captured?.appliedMin ?? null,
			applied_max_ms: null,
		};
	}
	await request('done', { method: 'POST', body: JSON.stringify({ manifest: observed, timestamps: captured?.timestamps }) });
}

const fail = (error) => request('error', { method: 'POST', body: error?.stack ?? String(error) });
window.onunhandledrejection = ({ reason }) => fail(reason);
run().catch(fail);
