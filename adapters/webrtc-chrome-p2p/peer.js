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

const { role, mode } = await (await request('config')).json();
const offering = role === 'impaired';
const sending = offering === (mode === 'sender');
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
		transceiver.setCodecPreferences(
			known.filter(({ mimeType }) => mimeType === codecs[kind] || mimeType === 'video/rtx'),
		);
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
	const incoming = new MediaStream(pc.getReceivers().map(({ track }) => track));
	const output = await capture(incoming);
	await connected;
	await publish('receiving', {});
	await read('sent');
	// Include delayed playout beyond the longest epoch-1 queue.
	await new Promise((resolve) => setTimeout(resolve, 3000));
	const { origin_ms } = await read('origin');
	return output.stop(origin_ms, offset);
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
	await request('done', { method: 'POST', body: JSON.stringify({ manifest: observed, timestamps: captured?.timestamps }) });
}

const fail = (error) => request('error', { method: 'POST', body: error?.stack ?? String(error) });
window.onunhandledrejection = ({ reason }) => fail(reason);
run().catch(fail);
