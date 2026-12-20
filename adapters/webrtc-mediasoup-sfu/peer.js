import { Device, version } from "mediasoup-client";

const device = new Device();
const context = new AudioContext({ sampleRate: 48000 });
const width = 1280,
	height = 720,
	size = width * height * 1.5;
const clock = () => performance.timeOrigin + performance.now();
let transport, source, reader, writer, video, callback, firstAudio;
let sink, pending;
function openSink() {
	sink = new Worker("/frames.js");
	pending = new Promise((resolve, reject) => {
		sink.onmessage = ({ data }) => (data === "done" ? resolve() : reject(Error(data)));
		sink.onerror = reject;
	});
}
const video_ms = [],
	blocks = [];
let presented = 0;
const ready = Promise.withResolvers();

async function readFrame() {
	const { value: bytes } = await reader.read(new Uint8Array(size + 6), { min: size + 6 });
	if (bytes?.length !== size + 6) throw Error("short Y4M");
	if (new TextDecoder().decode(bytes.subarray(0, 6)) !== "FRAME\n") throw Error("bad frame");
	return bytes.subarray(6);
}

window.setup = async ({ mode, routerRtpCapabilities, header }) => {
	// Active capture unlocks Chromium's codec backend stats. Never publish this track.
	window.permission = await navigator.mediaDevices.getUserMedia({ audio: true });
	await device.load({ routerRtpCapabilities });
	await context.resume();
	if (mode === "sender") {
		source = context.createBufferSource();
		source.buffer = await context.decodeAudioData(await (await fetch("/audio")).arrayBuffer());
		reader = (await fetch("/video")).body.getReader({ mode: "byob" });
		const { value } = await reader.read(new Uint8Array(header.length), { min: header.length });
		if (new TextDecoder().decode(value) !== header) throw Error("bad Y4M");
	}
	return device.recvRtpCapabilities;
};

function wire() {
	transport.on("connect", ({ dtlsParameters }, ok, fail) => connect(dtlsParameters).then(ok, fail));
	transport.on("connectionstatechange", (state) => {
		if (state === "connected") ready.resolve();
		if (["disconnected", "failed"].includes(state)) throw Error(state);
	});
}
window.connected = () => ready.promise;
window.send = async (options) => {
	transport = device.createSendTransport(options);
	wire();
	transport.on("produce", ({ kind, rtpParameters }, ok, fail) =>
		publish({ kind, rtpParameters }).then(ok, fail),
	);
	const destination = context.createMediaStreamDestination();
	source.connect(destination);
	// mediasoup-demo webcam and microphone settings. The SFU selects layers.
	await transport.produce({
		streamId: "bench",
		track: destination.stream.getAudioTracks()[0],
		codecOptions: { opusStereo: true, opusDtx: true, opusFec: true, opusNack: true },
	});
	const track = new MediaStreamTrackGenerator({ kind: "video" });
	writer = track.writable.getWriter();
	await transport.produce({
		track,
		streamId: "bench",
		codecOptions: { videoGoogleStartBitrate: 1000 },
		encodings: [
			{ scaleResolutionDownBy: 4, maxBitrate: 500000, scalabilityMode: "L1T3" },
			{ scaleResolutionDownBy: 2, maxBitrate: 1000000, scalabilityMode: "L1T3" },
			{ scaleResolutionDownBy: 1, maxBitrate: 5000000, scalabilityMode: "L1T3" },
		],
	});
};
window.play = async () => {
	const frames = source.buffer.duration * 30;
	let bytes = await readFrame();
	const start = context.currentTime;
	const origin = clock();
	source.start(start);
	const ended = new Promise((resolve) => (source.onended = resolve));
	for (let i = 0; i < frames; i++) {
		const frame = new VideoFrame(bytes, {
			format: "I420",
			codedWidth: width,
			codedHeight: height,
			timestamp: Math.round((i * 1e6) / 30),
		});
		await new Promise((resolve) => setTimeout(resolve, origin + (i * 1000) / 30 - clock()));
		await writer.write(frame);
		frame.close();
		if (i + 1 < frames) bytes = await readFrame();
	}
	if (!(await reader.read(new Uint8Array(1))).done) throw Error("extra Y4M data");
	await ended;
	return origin;
};

window.receive = async ({ options, subscriptions }) => {
	openSink();
	transport = device.createRecvTransport(options);
	wire();
	const stream = new MediaStream();
	for (const sub of subscriptions)
		stream.addTrack((await transport.consume({ ...sub, streamId: "bench" })).track);
	video = document.createElement("video");
	video.muted = true;
	video.srcObject = stream;
	document.body.append(video);
	video.play();
	function present(now, meta) {
		callback = video.requestVideoFrameCallback(present);
		presented = meta.presentedFrames;
		video_ms.push(performance.timeOrigin + meta.expectedDisplayTime);
		const frame = new VideoFrame(video);
		sink.postMessage(frame, [frame]);
	}
	callback = video.requestVideoFrameCallback(present);
	await context.audioWorklet.addModule(
		URL.createObjectURL(
			new Blob(
				[
					`
    registerProcessor('capture',class extends AudioWorkletProcessor{
      process([input]){
        this.port.postMessage({time:currentTime,samples:input[0]??new Float32Array(128)})
        return true
      }
    })
  `,
				],
				{ type: "text/javascript" },
			),
		),
	);
	const node = new AudioWorkletNode(context, "capture");
	node.port.onmessage = ({ data }) => {
		firstAudio ??= data.time;
		blocks.push(data.samples);
	};
	context.createMediaStreamSource(stream).connect(node).connect(context.destination);
};

window.finish = async (origin) => {
	// Drain the epoch's longest queue (cellular-deep, 2 s) plus playout.
	await new Promise((resolve) => setTimeout(resolve, 3000));
	video.cancelVideoFrameCallback(callback);
	// Only retain playout from the shared sender origin onward.
	const start = clock() + (firstAudio - context.currentTime) * 1000;
	const skip = Math.max(0, Math.ceil((origin - start) * 48));
	const capture_ms = start + skip / 48;
	await context.suspend();
	sink.postMessage(null);
	await pending;
	const samples = new Int16Array(blocks.length * 128);
	for (const [i, block] of blocks.entries())
		for (let j = 0; j < 128; j++)
			samples[i * 128 + j] = Math.max(-32768, Math.min(32767, Math.round(block[j] * 32768)));
	return {
		video_ms,
		audio: blocks.length ? [{ sample: 0, capture_ms }] : [],
		pcm: new Uint8Array(samples.buffer, skip * 2).toBase64(),
	};
};

window.inspect = async () => {
	const stats = await transport.getStats();
	const values = [...stats.values()];

	const pair = stats.get(values.find((s) => s.type === "transport").selectedCandidatePairId);
	const local = stats.get(pair.localCandidateId),
		remote = stats.get(pair.remoteCandidateId);
	// mediasoup's bandwidth probes have no codec and decode no frames.
	const media = values
		.filter(
			(s) => ["outbound-rtp", "inbound-rtp"].includes(s.type) && (s.codecId || s.framesDecoded !== 0),
		)
		.map((s) => ({
			kind: s.kind,
			codec: stats.get(s.codecId)?.mimeType.toLowerCase(),
			backend: s.encoderImplementation ?? s.decoderImplementation,
			rid: s.rid,
			frames: s.framesEncoded ?? s.framesDecoded,
			bytes: s.bytesSent ?? s.bytesReceived,
			width: s.frameWidth,
			height: s.frameHeight,
		}));
	const candidate = ({ address, port, protocol, candidateType, relatedAddress, relatedPort }) => ({
		address,
		port,
		protocol,
		candidateType,
		relatedAddress,
		relatedPort,
	});
	return {
		local: candidate(local),
		remote: candidate(remote),
		media,
		version,
		presented: video ? presented : undefined,
	};
};
