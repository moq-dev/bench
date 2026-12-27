import { Device, version } from 'mediasoup-client';
import { capture, monotonic, source } from './media.mjs';
import { encodedBytes, latencyBudget, media, mirror } from './webrtc-stats.mjs';

// Ask the SFU, which answers each request once.
async function call(name, value) {
	await signal(name, value);
	return signaled(name + '-reply');
}

const TAIL_MS = 10000;

function wire(transport, role) {
	transport.on('connect', ({ dtlsParameters }, done, fail) => {
		call('connect-' + role, dtlsParameters).then(done, fail);
	});
	return new Promise((resolve, reject) => {
		transport.on('connectionstatechange', (state) => {
			if (state === 'connected') resolve();
			if (state === 'failed') reject(Error('ICE failed'));
		});
	});
}

async function send(device, options, { role }, offset) {
	const input = await source();
	const transport = device.createSendTransport(options);
	const connected = wire(transport, role);
	transport.on('produce', ({ kind, rtpParameters }, done, fail) => {
		call('produce-' + kind, { role, kind, rtpParameters }).then(done, fail);
	});
	let video;
	for (const track of input.stream.getTracks()) {
		// The ladder, start bitrate, and Opus options of the mediasoup demo's RoomClient.
		const options =
			track.kind === 'audio'
				? { codecOptions: { opusStereo: false, opusDtx: true, opusFec: true, opusNack: true } }
				: {
						codecOptions: { videoGoogleStartBitrate: 1000 },
						encodings: [
							{ scaleResolutionDownBy: 4, maxBitrate: 500000, scalabilityMode: 'L1T3' },
							{ scaleResolutionDownBy: 2, maxBitrate: 1000000, scalabilityMode: 'L1T3' },
							{ scaleResolutionDownBy: 1, maxBitrate: 5000000, scalabilityMode: 'L1T3' },
						],
					};
		const producer = await transport.produce({ track, streamId: 'bench', ...options });
		if (track.kind === 'video') video = producer.rtpSender;
	}
	await connected;
	// Both legs must finish DTLS and attach capture, or early media is lost.
	await signaled('receiving');
	const { origin, finished } = await input.play();
	await signal('origin.json', { origin_ms: origin + offset });
	await finished;
	const ended = await transport.getStats();
	await signal('sent');
	// Keep answering NACKs until the receiver has drained.
	await signaled('received');
	return { transport, video, ended };
}

async function receive(device, options, { role, min_latency_ms }, offset) {
	const transport = device.createRecvTransport(options);
	const connected = wire(transport, role);
	const output = await capture();
	const receivers = [];
	for (const subscription of await call('consume', { role, rtpCapabilities: device.recvRtpCapabilities })) {
		const consumer = await transport.consume({ ...subscription, streamId: 'bench' });
		if (min_latency_ms !== null) consumer.rtpReceiver.jitterBufferTarget = min_latency_ms;
		receivers.push(consumer.rtpReceiver);
		output.attach(consumer.track);
	}
	await connected;
	await call('resume', {});
	await signal('receiving');
	await signaled('sent');
	// Include delayed playout beyond the longest epoch-1 queue (up to 5.2 s on cellular-deep).
	await new Promise((resolve) => setTimeout(resolve, TAIL_MS + (min_latency_ms ?? 0)));
	const { origin_ms } = await signaled('origin.json');
	const captured = await output.stop(origin_ms, offset);
	await signal('received');
	return { transport, receivers, ...captured };
}

globalThis.run = async (config) => {
	const { role, sending, min_latency_ms, max_latency_ms } = config;
	const offset = await monotonic();
	const { rtpCapabilities, transports } = await signaled('router');
	const device = new Device();
	await device.load({ routerRtpCapabilities: rtpCapabilities });
	const { transport, video, ended, receivers, timestamps, presentation } = await (sending ? send : receive)(device, transports[role], config, offset);

	// This Chromium build redacts codec implementations without an active
	// device. Hold one after capture until the report has been read, without sending it.
	const unlock = await navigator.mediaDevices.getUserMedia({ audio: true });
	const tuple = await call('tuple-' + role, {});
	const { manifest, streams, raw } = media({
		stats: await transport.getStats(),
		sending,
		encodings: video?.getParameters().encodings,
		ended,
		// mediasoup-client exposes no public handle on its peer connection.
		local: transport.handler._pc.localDescription.sdp,
		remote: transport.handler._pc.remoteDescription.sdp,
	});
	for (const track of unlock.getTracks()) track.stop();
	mirror(manifest, tuple);
	if (sending && role === 'impaired') manifest.encoded_bytes = { up: encodedBytes(streams) };
	manifest[sending ? 'sender' : 'receiver'] = { ...raw, tuple, presentation };
	if (!sending) Object.assign(manifest, latencyBudget(receivers, min_latency_ms, max_latency_ms));
	manifest.versions = { 'mediasoup-client': version };
	// Stay connected until the other role has read its selected pair.
	await signal('finished-' + role);
	await signaled('finished-' + (role === 'peer' ? 'impaired' : 'peer'));
	// Only the role beside the SFU reports what it saw.
	if (role === 'peer') {
		const report = await call('report', {});
		manifest.versions.mediasoup = report.version;
		manifest.server_pid = report.server_pid;
		manifest.simulcast = { ...manifest.simulcast, sfu_rids: report.rids };
		manifest.consumer_layers = report.consumer_layers;
		if (config.mode === 'receiver') manifest.encoded_bytes = { down: report.offered.audio + report.offered.video };
	}
	return { manifest, timestamps };
};
