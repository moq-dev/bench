// Chromium exposes the track interfaces on Window. Transfer their streams
// so neither media loop shares an event loop with signaling or getStats().
function worker(job, streams) {
	const thread = new Worker(new URL('./worker.mjs', import.meta.url), { type: 'module' });
	const ready = Promise.withResolvers();
	const finished = Promise.withResolvers();
	let failure = ready.reject;
	thread.onerror = (event) => failure(Error(`${event.filename ?? 'worker'}:${event.lineno ?? 0}: ${event.message}`));
	thread.onmessageerror = () => failure(Error('worker message deserialization failed'));
	thread.onmessage = ({ data }) => {
		if (data === 'ready') {
			failure = finished.reject;
			ready.resolve();
		} else if (data.error) {
			failure(Error(data.error));
		} else {
			finished.resolve(data);
		}
	};
	thread.postMessage({ job, ...streams }, Object.values(streams));
	return { thread, ready: ready.promise, finished: finished.promise };
}

// Chromium only accepts explicit copy formats for RGB conversions.
export async function copyI420(frame) {
	if (frame.format !== 'I420') throw Error('expected decoded I420, got ' + frame.format);
	const { width, height } = frame.visibleRect;
	const data = new Uint8Array(4 + frame.allocationSize());
	const header = new DataView(data.buffer);
	header.setUint16(0, width, true);
	header.setUint16(2, height, true);
	await frame.copyTo(data.subarray(4));
	return data;
}

// Prepare the stamped clip before negotiating media. Call play once connected.
export async function source() {
	const video = new MediaStreamTrackGenerator({ kind: 'video' });
	const audio = new MediaStreamTrackGenerator({ kind: 'audio' });
	const input = worker('send', { video: video.writable, audio: audio.writable });
	await input.ready;
	return {
		stream: new MediaStream([video, audio]),
		play() {
			input.thread.postMessage({ command: 'play' });
			return input.finished;
		},
	};
}

// Attach to both incoming tracks before playback. Stop after draining playout.
export async function capture(stream) {
	const tracks = {};
	for (const track of stream.getTracks()) {
		if (tracks[track.kind]) throw Error('duplicate ' + track.kind);
		// The one-frame video default loses bursts while the previous frame
		// uploads. Allow up to epoch 1's longest queue (cellular-deep, 2 s).
		const maxBufferSize = 2 * (track.kind === 'video' ? 30 : 100);
		tracks[track.kind] = new MediaStreamTrackProcessor({ track, maxBufferSize }).readable;
	}
	if (!tracks.video || !tracks.audio) throw Error('expected audio and video');
	// Chromium pulls remote audio only during active playout. The processor
	// captures the track directly, upstream of the device's output buffers.
	const playout = new Audio();
	playout.srcObject = new MediaStream(stream.getAudioTracks());
	await playout.play();
	const output = worker('receive', tracks);
	await output.ready;
	return {
		async stop(origin_ms) {
			playout.pause();
			output.thread.postMessage({ command: 'stop', origin: origin_ms });
			return { origin_ms, ...(await output.finished) };
		},
	};
}
