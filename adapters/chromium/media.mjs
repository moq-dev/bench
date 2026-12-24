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
			failure = finished.reject;
			ready.resolve();
		} else if (data.error) {
			failure(Error(data.error));
		} else if ('origin' in data) {
			started.resolve(data.origin);
		} else {
			finished.resolve(data);
		}
	};
	thread.postMessage({ job, ...streams }, Object.values(streams));
	return { thread, ready: ready.promise, started: started.promise, finished: finished.promise };
}

// Measure the milliseconds to add to this browser's performance clock, workers
// included, to read the host's CLOCK_MONOTONIC. Both tick together.
export async function monotonic() {
	const now = () => performance.timeOrigin + performance.now();
	let best;
	for (let i = 0; i < 30; ++i) {
		const before = now();
		const response = await fetch('clock', { cache: 'no-store' });
		if (!response.ok) throw Error('clock: ' + response.status);
		const host = Number(await response.text());
		const rtt = now() - before;
		// The tightest round trip bounds the error best.
		if (!best || rtt < best.rtt) best = { rtt, offset: host - before - rtt / 2 };
	}
	if (!(best.rtt <= 10)) throw Error('cannot place the page on the host clock: ' + best.rtt + ' ms');
	return best.offset;
}

// Prepare the stamped clip before negotiating media. Call play once connected.
export async function source() {
	const video = new MediaStreamTrackGenerator({ kind: 'video' });
	const audio = new MediaStreamTrackGenerator({ kind: 'audio' });
	const input = worker('send', { video: video.writable, audio: audio.writable });
	await input.ready;
	return {
		stream: new MediaStream([video, audio]),
		// Resolves as frame zero starts. Await finished for the whole clip.
		async play() {
			input.thread.postMessage({ command: 'play' });
			const origin = await Promise.race([input.started, input.finished]);
			return { origin, finished: input.finished };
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
	void playout.play();
	const output = worker('receive', tracks);
	await output.ready;
	return {
		// The origin and every returned time are CLOCK_MONOTONIC. The offset
		// from monotonic() converts them for this browser.
		async stop(origin_ms, offset) {
			playout.pause();
			output.thread.postMessage({ command: 'stop', origin: origin_ms - offset });
			const { video, audio } = await output.finished;
			const host = (entry) => ({ ...entry, capture_ms: entry.capture_ms + offset });
			return { origin_ms, video: video.map(host), audio: audio.map(host) };
		},
	};
}
