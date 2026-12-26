import { capture, monotonic, source } from './media.mjs';
import { encodedBytes, latencyBudget, media, sample } from './webrtc-stats.mjs';

const TAIL_MS = 10000;
const codecs = { audio: 'audio/opus', video: 'video/H264' };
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
	await signal(description.type, pc.localDescription.toJSON());
}

async function negotiate({ offering, sending }, stream) {
	if (!offering) await pc.setRemoteDescription(await signaled('offer'));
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
	if (offering) await pc.setRemoteDescription(await signaled('answer'));
}

async function send(input, offset) {
	await connected;
	// Both ends must finish DTLS and attach capture, or early media is lost.
	await signaled('receiving');
	const { origin, finished } = await input.play();
	await signal('origin.json', { origin_ms: origin + offset });
	await finished;
	await signal('sent');
	// Keep answering NACKs until the receiver has drained.
	await signaled('received');
}

async function receive({ min_latency_ms }, offset) {
	const output = await capture();
	for (const receiver of pc.getReceivers()) {
		if (min_latency_ms !== null) receiver.jitterBufferTarget = min_latency_ms;
		output.attach(receiver.track);
	}
	await connected;
	await signal('receiving');
	await signaled('sent');
	// Include delayed playout beyond the longest epoch-1 queue (up to 5.2 s on cellular-deep).
	await new Promise((resolve) => setTimeout(resolve, TAIL_MS + (min_latency_ms ?? 0)));
	const { origin_ms } = await signaled('origin.json');
	const captured = await output.stop(origin_ms, offset);
	await signal('received');
	return captured;
}

globalThis.run = async (config) => {
	const { sending, min_latency_ms, max_latency_ms } = config;
	const offering = config.role === 'impaired';
	const offset = await monotonic();
	const input = sending && (await source());
	await negotiate({ offering, sending }, input?.stream);

	const trace = [];
	const start = performance.now();
	const timer = setInterval(() => {
		const elapsed_ms = performance.now() - start;
		trace.push(pc.getStats().then((stats) => ({ elapsed_ms, ...sample(stats, ({ kind }) => kind) })));
	}, 500);
	const captured = await (sending ? send(input, offset) : receive(config, offset));
	clearInterval(timer);

	// This Chromium build redacts codec implementations without an active
	// device. Hold one after capture until the report has been read, without sending it.
	const unlock = await navigator.mediaDevices.getUserMedia({ audio: true });
	const { manifest, streams, raw } = media({ stats: await pc.getStats(), sending });
	for (const track of unlock.getTracks()) track.stop();
	Object.assign(
		manifest,
		sending ? { encoded_bytes: { [offering ? 'up' : 'down']: encodedBytes(streams) } } : { received_bytes: encodedBytes(streams) },
		{ [sending ? 'sender' : 'receiver']: { ...raw, trace: await Promise.all(trace), presentation: captured?.presentation } },
		!sending && latencyBudget(pc.getReceivers(), min_latency_ms, max_latency_ms),
	);
	// Stay connected until both ends have read their reports.
	await signal('observed-' + config.role);
	await signaled('observed-' + (offering ? 'peer' : 'impaired'));
	return { manifest, timestamps: captured?.timestamps };
};
