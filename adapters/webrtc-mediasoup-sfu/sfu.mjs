// Route one publisher to one subscriber. Signaling is one request and one
// reply file per call, so the SFU never listens for anything but media.
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { parseArgs } from 'node:util';
import { monotonic, publish, published } from '../chromium/driver.mjs';

const mediasoup = createRequire(import.meta.url)(join(process.env.BENCH_MEDIASOUP_SFU, 'node_modules/mediasoup'));
const { values: args } = parseArgs({
	options: { 'control-dir': { type: 'string' }, 'local-ip': { type: 'string' } },
});
const file = (name) => `${args['control-dir']}/${name}`;

// Answer a single call to this name.
async function serve(name, handle) {
	publish(file(name + '-reply'), await handle(await published(file(name))));
}

const worker = await mediasoup.createWorker();
worker.on('died', (error) => {
	throw error;
});
const router = await worker.createRouter({
	mediaCodecs: [
		// RFC 7587 maps Opus as opus/48000/2 even when the negotiated stream is mono.
		{ kind: 'audio', mimeType: 'audio/opus', clockRate: 48000, channels: 2 },
		{
			kind: 'video',
			mimeType: 'video/H264',
			clockRate: 90000,
			parameters: { 'packetization-mode': 1, 'profile-level-id': '42e01f', 'level-asymmetry-allowed': 1 },
		},
	],
});

const transports = {};
const offers = {};
for (const [role, ip] of [['impaired', args['local-ip']], ['peer', '127.0.0.1']]) {
	const transport = await router.createWebRtcTransport({
		listenInfos: [{ protocol: 'udp', ip }],
		initialAvailableOutgoingBitrate: 1000000,
	});
	const { id, iceParameters, iceCandidates, dtlsParameters } = transport;
	transports[role] = transport;
	offers[role] = { id, iceParameters, iceCandidates, dtlsParameters };
}

const producers = { audio: Promise.withResolvers(), video: Promise.withResolvers() };
const consumers = [];
// Encoded payload offered to the subscriber before link loss, without retransmissions.
const offered = { audio: 0, video: 0 };
const layers = [];

async function produce({ role, ...options }) {
	const producer = await transports[role].produce(options);
	producers[options.kind].resolve(producer);
	return { id: producer.id };
}

async function consume({ role, rtpCapabilities }) {
	const subscriptions = [];
	for (const kind of ['audio', 'video']) {
		const { id: producerId } = await producers[kind].promise;
		const consumer = await transports[role].consume({
			producerId,
			rtpCapabilities,
			// Repair Opus as well as video, like the mediasoup demo.
			enableRtx: true,
			paused: true,
		});
		const counted = new Set();
		consumer.on('trace', (event) => {
			const { isRtx, rtpPacket } = event.info;
			// Opus repairs repeat the original packet, and mediasoup 3.34.1 emits every trace twice.
			const packet = rtpPacket.timestamp * 2 ** 16 + rtpPacket.sequenceNumber;
			if (isRtx || counted.has(packet)) return;
			counted.add(packet);
			offered[kind] += rtpPacket.payloadSize;
		});
		// CLOCK_MONOTONIC, like origin.json, to line up with the profile steps.
		consumer.on('layerschange', (layer) => layers.push({ time_ms: monotonic(), ...layer }));
		await consumer.enableTraceEvent(['rtp']);
		consumers.push(consumer);
		subscriptions.push({ id: consumer.id, producerId, kind, rtpParameters: consumer.rtpParameters });
	}
	return subscriptions;
}

async function tuple(role) {
	const [stats] = await transports[role].getStats();
	return stats.iceSelectedTuple;
}

async function report() {
	const video = await producers.video.promise;
	return {
		version: mediasoup.version,
		server_pid: worker.pid,
		rids: video.rtpParameters.encodings.map(({ rid }) => rid),
		offered,
		consumer_layers: layers,
	};
}

const calls = [
	...['impaired', 'peer'].flatMap((role) => [
		serve('connect-' + role, (dtlsParameters) => transports[role].connect({ dtlsParameters })),
		serve('tuple-' + role, () => tuple(role)),
	]),
	serve('produce-audio', produce),
	serve('produce-video', produce),
	serve('consume', consume),
	serve('resume', () => Promise.all(consumers.map((consumer) => consumer.resume())).then(() => ({}))),
	serve('report', report),
];
publish(file('router'), { rtpCapabilities: router.rtpCapabilities, transports: offers });
await Promise.all(calls);
worker.close();
