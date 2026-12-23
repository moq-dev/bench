// Chromium exposes the track interfaces on Window. Transfer their streams
// so neither media loop shares an event loop with signaling or getStats().
function worker(job, streams) {
	const thread = new Worker(new URL('./worker.mjs', import.meta.url), { type: 'module' });
	const ready = Promise.withResolvers();
	const started = Promise.withResolvers();
	const finished = Promise.withResolvers();
	let failure = ready.reject;
	thread.onerror = (event) => failure(Error(event.message));
	thread.onmessage = ({ data }) => {
		if (data === 'ready') {
			failure = (error) => {
				started.reject(error);
				finished.reject(error);
			};
			ready.resolve();
		} else if ('origin' in data) {
			started.resolve(data.origin);
		} else if (data.error) {
			failure(Error(data.error));
		} else {
			finished.resolve(data);
		}
	};
	thread.postMessage({ job, ...streams }, Object.values(streams));
	return { thread, ready: ready.promise, started: started.promise, finished: finished.promise };
}

// Prepare the stamped clip before negotiating media. Call play once connected.
export async function source() {
	const video = new MediaStreamTrackGenerator({ kind: 'video' });
	const audio = new MediaStreamTrackGenerator({ kind: 'audio' });
	const input = worker('send', { video: video.writable, audio: audio.writable });
	await input.ready;
	return {
		stream: new MediaStream([video, audio]),
		// Resolves with the origin as frame zero starts, long before `finished`.
		play() {
			input.thread.postMessage({ command: 'play' });
			return input.started;
		},
		finished: input.finished,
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
	void playout.play();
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
