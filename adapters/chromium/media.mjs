// Chromium exposes the track interfaces on Window. Transfer their streams
// so neither media loop shares an event loop with signaling or getStats().
function worker(job, streams = {}) {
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

// Name a decoded frame alike in a VideoFrame and in Chromium's presentation
// callbacks. WebRTC rebases media time per consumer, so only RTP time matches.
// Other tracks keep the exact timestamp their producer wrote.
export const frameId = (rtpTimestamp, timestamp) => rtpTimestamp ?? Math.round(timestamp);

// Give every decoded frame one presentation time, in order. Callbacks coalesce,
// so a frame without its own takes the last observed delay after delivery, no
// later than the next observed frame that replaced it.
export function presented(frames, shown) {
	const times = frames.map(({ id }) => shown.get(id));
	const known = times.findIndex((time) => time !== undefined);
	if (frames.length && known < 0) throw Error('Chromium presented no captured frame');
	let delay = times[known] - frames[known]?.time;
	let previous = -Infinity;
	return frames.map(({ time, width, height }, i) => {
		let capture_ms = times[i];
		if (capture_ms === undefined) {
			const next = times.slice(i + 1).find((later) => later !== undefined) ?? Infinity;
			capture_ms = Math.min(time + delay, next);
		} else {
			delay = capture_ms - time;
		}
		// Order frames replaced within one refresh a microsecond apart.
		capture_ms = previous = Math.max(capture_ms, previous + 0.001);
		return { capture_ms, width, height };
	});
}

const median = (values) => values.toSorted((a, b) => a - b)[values.length >> 1];

// Measure the display's refresh interval. Late callbacks skip whole refreshes.
async function refreshInterval() {
	const frame = () => new Promise(requestAnimationFrame);
	let previous = await frame();
	let interval = Infinity;
	for (let i = 0; i < 30; ++i) {
		const time = await frame();
		interval = Math.min(interval, time - previous);
		previous = time;
	}
	if (!(interval > 0)) throw Error('unknown display refresh interval');
	return interval;
}

// Chromium picks each frame for the refresh after its compositor frame. A real
// display reports that scanout delay in expectedDisplayTime. Headless output
// reports none, so return the refresh to add back.
export function scanout(feedback_ms, refresh_ms) {
	return feedback_ms < refresh_ms / 2 ? refresh_ms : 0;
}

// Prepare to capture one video and one audio track. Preparing takes half a
// second, so finish it before media flows, then attach each track as it arrives.
export async function capture() {
	const refresh_ms = await refreshInterval();
	const output = worker('receive');
	// Chromium pulls remote audio only during active playout. Keep it apart from
	// the video element, which waits for a first frame before playing anything.
	const playout = new Audio();
	// Chromium reports when it expects to display each frame of a rendered video.
	const screen = document.createElement('video');
	screen.autoplay = true;
	screen.muted = true;
	document.body.append(screen);
	const shown = new Map();
	const feedback = [];
	// Chromium can slow the whole display while only video plays, so keep timing it.
	const refreshes = [];
	let presented_frames = 0;
	screen.requestVideoFrameCallback(function observe(_, frame) {
		if (feedback.length % 30 === 0)
			requestAnimationFrame((first) => requestAnimationFrame((second) => refreshes.push(second - first)));
		const id = frameId(frame.rtpTimestamp, frame.mediaTime * 1e6);
		if (!shown.has(id)) shown.set(id, performance.timeOrigin + frame.expectedDisplayTime);
		presented_frames = frame.presentedFrames;
		feedback.push(frame.expectedDisplayTime - frame.presentationTime);
		screen.requestVideoFrameCallback(observe);
	});
	// The processor taps audio as Chromium fills the output device's buffers.
	// A context on the same default device reports how long they take to play.
	const device = new AudioContext();
	await output.ready;
	const attached = new Set();
	return {
		// Everything before this call is lost, so attach the moment a track
		// arrives. Nothing here waits, or the track would play on unread.
		attach(track) {
			const { kind } = track;
			if (attached.has(kind)) throw Error('duplicate ' + kind);
			attached.add(kind);
			// The one-frame video default loses bursts while the previous frame
			// uploads. Allow up to epoch 1's longest queue (cellular-deep, 2 s).
			const maxBufferSize = 2 * (kind === 'video' ? 30 : 100);
			const stream = new MediaStreamTrackProcessor({ track, maxBufferSize }).readable;
			output.thread.postMessage({ command: 'attach', kind, stream }, [stream]);
			const element = kind === 'video' ? screen : playout;
			element.srcObject = new MediaStream([track]);
			if (kind === 'audio') void playout.play();
		},
		// The origin and every timestamp are CLOCK_MONOTONIC. The offset from
		// monotonic() converts them for this browser.
		async stop(origin_ms, offset) {
			if (attached.size !== 2) throw Error('expected audio and video');
			const audio_output_ms = device.outputLatency * 1000;
			if (device.state !== 'running' || !(audio_output_ms > 0)) throw Error('unknown audio output latency');
			playout.pause();
			void device.close();
			output.thread.postMessage({ command: 'stop', origin: origin_ms - offset });
			const { video, audio } = await output.finished;
			// Without any video there is no display feedback to report.
			const display_feedback_ms = median(feedback) ?? null;
			const scanout_ms = feedback.length ? scanout(display_feedback_ms, refresh_ms) : 0;
			const shift = (delay) => (entry) => ({ ...entry, capture_ms: entry.capture_ms + delay + offset });
			return {
				timestamps: {
					origin_ms,
					video: presented(video, shown).map(shift(scanout_ms)),
					audio: audio.map(shift(audio_output_ms)),
				},
				presentation: {
					audio_output_ms, refresh_ms, display_feedback_ms, scanout_ms,
					playing_refresh_ms: median(refreshes) ?? null,
					decoded_frames: video.length,
					presented_frames,
					estimated_frames: video.filter(({ id }) => !shown.has(id)).length,
				},
			};
		},
	};
}
