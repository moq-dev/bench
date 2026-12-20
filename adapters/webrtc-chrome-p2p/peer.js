import { codecs, observe } from './stats.mjs';
const sender = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
const receiver = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
const video = document.querySelector('video');
const clock = new AudioContext({ sampleRate: 48000 });
const audio = clock.createBufferSource();
const destination = clock.createMediaStreamDestination();
const generator = new MediaStreamTrackGenerator({ kind: 'video' });
const stream = new MediaStream([generator, ...destination.stream.getAudioTracks()]);
let initiator, candidate, reader;

function preferences(transceiver) {
	const kind = transceiver.receiver.track.kind;
	transceiver.setCodecPreferences(
		RTCRtpSender.getCapabilities(kind).codecs.filter(
			(c) => c.mimeType === codecs[kind] || c.mimeType === 'video/rtx',
		),
	);
}

async function prepare(mode) {
	// Grant capture permission for unredacted ICE stats. No fake tracks are sent.
	window.permission = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
	initiator = mode === 'sender' ? sender : receiver;
	const target = initiator === sender ? receiver : sender;
	const bound = new Promise((resolve, reject) => {
		target.onicecandidate = ({ candidate: c }) => {
			if (!c) return reject(Error('no loopback ICE socket'));
			if (c.address === '127.0.0.1' && c.protocol === 'udp' && c.type === 'host') resolve(c);
		};
	});
	for (const track of stream.getTracks())
		preferences(sender.addTransceiver(track, { direction: 'sendonly', streams: [stream] }));
	receiver.ontrack = (e) => {
		video.srcObject = e.streams[0];
	};
	// Signal the original descriptions before gathering. Never forward trickle ICE.
	const offer = await sender.createOffer();
	await sender.setLocalDescription(offer);
	await receiver.setRemoteDescription(offer);
	receiver.getTransceivers().forEach(preferences);
	const answer = await receiver.createAnswer();
	await receiver.setLocalDescription(answer);
	await sender.setRemoteDescription(answer);
	candidate = await bound;
	audio.buffer = await clock.decodeAudioData(await (await fetch('audio')).arrayBuffer());
	audio.connect(destination);
	reader = (await fetch('video')).body.getReader({ mode: 'byob' });
	const header = 'YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n';
	if (new TextDecoder().decode(await read(header.length)) !== header) throw Error('unexpected Y4M');
	await setupCapture();
	return candidate.address + ':' + candidate.port;
}

async function read(n) {
	const { value } = await reader.read(new Uint8Array(n), { min: n });
	if (value.length !== n) throw Error('short Y4M');
	return value;
}

async function play(port, mode, target) {
	const connected = new Promise((resolve, reject) => {
		initiator.onconnectionstatechange = () => {
			if (initiator.connectionState === 'connected') resolve();
			if (initiator.connectionState === 'failed') reject(Error('ICE failed'));
		};
	});
	const fields = candidate.candidate.split(' ');
	fields.splice(4, 2, '127.0.0.2', String(port));
	await initiator.addIceCandidate({ ...candidate.toJSON(), candidate: fields.join(' ') });
	await connected;
	await clock.resume();
	const writer = generator.writable.getWriter();
	const origin = clock.currentTime;
	startTime = origin;
	timestamps.origin_ms = performance.now();
	audio.start(origin);
	for (let i = 0; i < audio.buffer.duration * 30; i++) {
		const bytes = await read(6 + (1280 * 720 * 3) / 2);
		if (new TextDecoder().decode(bytes.subarray(0, 6)) !== 'FRAME\n') throw Error('invalid frame');
		const deadline = origin + i / 30;
		await new Promise((resolve) =>
			setTimeout(resolve, timestamps.origin_ms + (i * 1000) / 30 - performance.now()),
		);
		const frame = new VideoFrame(bytes.subarray(6), {
			format: 'I420',
			codedWidth: 1280,
			codedHeight: 720,
			timestamp: Math.round(deadline * 1e6),
		});

		await writer.write(frame);
		frame.close();
	}
	// Include delayed playout beyond the longest epoch-1 queue.
	await new Promise((resolve) => setTimeout(resolve, 3000));

	await finishCapture();
	return { timestamps, manifest: await observe(sender, receiver, mode, port, target) };
}

const timestamps = { video_ms: [], audio: [] };
const samples = [];
let upload, callback, tap, worker, startTime;

async function post(name, body) {
	const response = await fetch(name, { method: 'POST', body });
	if (!response.ok) throw Error('failed to write ' + name);
	return response.text();
}

async function setupCapture() {
	worker = new Worker('canvas.js');
	upload = new Promise((resolve, reject) => {
		worker.onmessage = (e) => (e.data === 'done' ? resolve() : reject(Error(e.data)));
		worker.onerror = (e) => reject(Error(e.message));
	});
	function capture(now, meta) {
		callback = video.requestVideoFrameCallback(capture);
		timestamps.video_ms.push(meta.expectedDisplayTime);
		const frame = new VideoFrame(video);
		worker.postMessage(frame, [frame]);
	}
	callback = video.requestVideoFrameCallback(capture);
	await clock.audioWorklet.addModule('audio.js');
	tap = new AudioWorkletNode(clock, 'tap', { channelCount: 1, channelCountMode: 'explicit' });
	clock.createMediaStreamSource(video.srcObject).connect(tap).connect(clock.destination);
	tap.port.onmessage = ({ data }) => {
		if (startTime === undefined || data.time < startTime) return;
		if (!samples.length)
			timestamps.audio.push({
				sample: 0,
				capture_ms: timestamps.origin_ms + (data.time - startTime) * 1000,
			});
		samples.push(data.pcm);
	};
}

async function finishCapture() {
	video.cancelVideoFrameCallback(callback);
	tap.port.close();
	worker.postMessage(null);
	const count = samples.reduce((n, b) => n + b.length, 0);
	const wav = new DataView(new ArrayBuffer(count * 2));
	let offset = 0;
	for (const block of samples)
		for (const x of block) {
			wav.setInt16(offset, Math.max(-32768, Math.min(32767, Math.round(x * 32768))), true);
			offset += 2;
		}
	await Promise.all([upload, post('pcm', wav.buffer)]);
}

async function run() {
	const mode = await post('mode', '');
	const target = await prepare(mode);
	const port = Number(await post('target', target));
	await post('done', JSON.stringify(await play(port, mode, target)));
}
run().catch((error) => post('error', error.stack));
