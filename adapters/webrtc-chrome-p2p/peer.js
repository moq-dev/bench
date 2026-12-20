import { codecs, observe, sample } from './stats.mjs';
import { capture, source } from './media.mjs';

const sender = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
const receiver = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
const incoming = new MediaStream();

function preferences(transceiver) {
	const kind = transceiver.receiver.track.kind;
	transceiver.setCodecPreferences(
		RTCRtpSender.getCapabilities(kind).codecs.filter(
			(c) => c.mimeType === codecs[kind] || c.mimeType === 'video/rtx',
		),
	);
}

function connected(pc) {
	return new Promise((resolve, reject) => {
		pc.onconnectionstatechange = () => {
			if (pc.connectionState === 'connected') resolve();
			if (pc.connectionState === 'failed') reject(Error('ICE failed'));
		};
		pc.onconnectionstatechange();
	});
}

async function post(name, body) {
	const response = await fetch(name, { method: 'POST', body });
	if (!response.ok) throw Error('failed to write ' + name);
	return response.text();
}

async function run() {
	const mode = await post('mode', '');
	// Reveal host candidates without keeping any fake device active during playback.
	const permission = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
	for (const track of permission.getTracks()) track.stop();
	const input = await source();
	const { stream } = input;
	const initiator = mode === 'sender' ? sender : receiver;
	const target = initiator === sender ? receiver : sender;
	const bound = new Promise((resolve, reject) => {
		target.onicecandidate = ({ candidate: c }) => {
			if (!c) return reject(Error('no loopback ICE socket'));
			if (c.address === '127.0.0.1' && c.protocol === 'udp' && c.type === 'host') resolve(c);
		};
	});
	for (const track of stream.getTracks())
		preferences(sender.addTransceiver(track, { direction: 'sendonly', streams: [stream] }));
	receiver.ontrack = (e) => incoming.addTrack(e.track);
	// Signal the original descriptions before gathering. Never forward trickle ICE.
	const offer = await sender.createOffer();
	await sender.setLocalDescription(offer);
	await receiver.setRemoteDescription(offer);
	receiver.getTransceivers().forEach(preferences);
	const answer = await receiver.createAnswer();
	await receiver.setLocalDescription(answer);
	await sender.setRemoteDescription(answer);
	const candidate = await bound;
	const output = await capture(incoming);
	const address = candidate.address + ':' + candidate.port;
	const port = Number(await post('target', address));
	const ready = Promise.all([connected(sender), connected(receiver)]);
	const fields = candidate.candidate.split(' ');
	fields.splice(4, 2, '127.0.0.2', String(port));
	await initiator.addIceCandidate({ ...candidate.toJSON(), candidate: fields.join(' ') });
	await ready;
	const trace = [];
	const start = performance.now();
	const timer = setInterval(() => trace.push(sample(sender, receiver, performance.now() - start)), 500);
	const origin = await input.play();
	// Include delayed playout beyond the longest epoch-1 queue.
	await new Promise((resolve) => setTimeout(resolve, 3000));
	clearInterval(timer);
	const timestamps = await output.stop(origin);
	// This Chromium build redacts codec implementations without an active
	// device. Read them after capture, without sending the permission track.
	const unlock = await navigator.mediaDevices.getUserMedia({ audio: true });
	let manifest;
	try {
		manifest = await observe(sender, receiver, mode, port, address);
	} finally {
		for (const track of unlock.getTracks()) track.stop();
	}
	manifest.trace = await Promise.all(trace);
	await post('done', JSON.stringify({ timestamps, manifest }));
}
window.onunhandledrejection = ({ reason }) => post('error', reason.stack ?? String(reason));
run().catch((error) => post('error', error.stack));
