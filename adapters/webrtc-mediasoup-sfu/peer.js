import { Device, version } from 'mediasoup-client';
import { capture, monotonic, source } from './media.mjs';
import { observe } from './stats.js';

async function request(path, options) {
	const response = await fetch(path, options);
	if (!response.ok) throw Error(path + ': ' + response.status);
	return response;
}

// Signal through files the SFU and the other role can read. Reading waits for the file.
const read = async (name) => (await request('control/' + name)).json();
const publish = (name, value) => request('control/' + name, { method: 'POST', body: JSON.stringify(value) });
async function call(name, value) {
	await publish(name, value);
	return read(name + '-reply');
}

const { role, mode, min_latency_ms: minLatencyMs, max_latency_ms: maxLatencyMs } = await (await request('config')).json();
const sending = (role === 'impaired') === (mode === 'sender');
const TAIL_MS = 6000;

function wire(transport) {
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

async function send(device, options, offset) {
	const input = await source();
	const transport = device.createSendTransport(options);
	const connected = wire(transport);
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
	await read('receiving');
	const { origin, finished } = await input.play();
	await publish('origin', { origin_ms: origin + offset });
	await finished;
	await publish('sent', {});
	// Keep answering NACKs until the receiver has drained.
	await read('received');
	return { transport, video };
}

async function receive(device, options, offset) {
	const transport = device.createRecvTransport(options);
	const connected = wire(transport);
	const output = await capture();
	const consumers = [];
	for (const subscription of await call('consume', { role, rtpCapabilities: device.recvRtpCapabilities })) {
		const consumer = await transport.consume({ ...subscription, streamId: 'bench' });
		if (minLatencyMs != null && consumer.rtpReceiver) consumer.rtpReceiver.jitterBufferTarget = minLatencyMs;
		consumers.push(consumer);
		output.attach(consumer.track);
	}
	await connected;
	await call('resume', {});
	await publish('receiving', {});
	await read('sent');
	// Include delayed playout beyond the longest epoch-1 queue (up to 5.2 s on cellular-deep).
	await new Promise((resolve) => setTimeout(resolve, TAIL_MS + (minLatencyMs ?? 0)));
	const { origin_ms } = await read('origin');
	const appliedMin =
		minLatencyMs != null && consumers.some((c) => c.rtpReceiver)
			? Math.round(Math.max(...consumers.map((c) => c.rtpReceiver?.jitterBufferTarget ?? 0)))
			: null;
	return { transport, appliedMin, ...(await output.stop(origin_ms, offset)) };
}

async function run() {
	// Reveal host candidates without keeping any fake device active during playback.
	const permission = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
	for (const track of permission.getTracks()) track.stop();
	const offset = await monotonic();
	const { rtpCapabilities, transports } = await read('router');
	const device = new Device();
	await device.load({ routerRtpCapabilities: rtpCapabilities });
	const { transport, video, timestamps, presentation, appliedMin } = await (sending ? send : receive)(device, transports[role], offset);

	// This Chromium build redacts codec implementations without an active
	// device. Read them after capture, without sending the permission track.
	const unlock = await navigator.mediaDevices.getUserMedia({ audio: true });
	const manifest = observe({
		stats: await transport.getStats(),
		tuple: await call('tuple-' + role, {}),
		// mediasoup-client exposes no public handle on its peer connection.
		local: transport.handler._pc.localDescription.sdp,
		remote: transport.handler._pc.remoteDescription.sdp,
		encodings: video?.getParameters().encodings,
		up: sending && role === 'impaired',
	});
	for (const track of unlock.getTracks()) track.stop();
	if (presentation) manifest.receiver.presentation = presentation;
	if (!sending && (minLatencyMs != null || maxLatencyMs != null)) {
		manifest.latency_budget = {
			requested_min_ms: minLatencyMs ?? null,
			requested_max_ms: maxLatencyMs ?? null,
			applied_min_ms: appliedMin ?? null,
			applied_max_ms: null,
		};
	}
	manifest.versions = { 'mediasoup-client': version };
	await request('done', { method: 'POST', body: JSON.stringify({ manifest, timestamps }) });
}

const fail = (error) => request('error', { method: 'POST', body: error?.stack ?? String(error) });
window.onunhandledrejection = ({ reason }) => fail(reason);
run().catch(fail);
