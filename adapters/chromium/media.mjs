import { recording } from './audio.mjs';
import { SpeakerClock } from './speaker.mjs';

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
	return (await clockSample()).offset - performance.timeOrigin;
}

// A page reports performance.now() relative to its own origin. Probe entirely in
// the page so Playwright scheduling never enters the measured round trip.
export async function clockSample() {
	const limit = 10;
	let best;
	for (let i = 0; i < 30; ++i) {
		const before = performance.now();
		const response = await fetch('clock', { cache: 'no-store' });
		if (!response.ok) throw Error('clock: ' + response.status);
		const host = Number(await response.text());
		const rtt = performance.now() - before;
		if (!Number.isFinite(host) || host <= 0) throw Error('invalid host clock');
		// Give a busy loopback server one probe budget to drain before the next sample.
		if (rtt > limit && i < 29) await new Promise((resolve) => setTimeout(resolve, limit));
		// The tightest round trip bounds the error best.
		if (!best || rtt < best.rtt) best = { rtt, offset: host - before - rtt / 2 };
	}
	if (!(best.rtt <= limit)) throw Error('cannot place the page on the host clock: ' + best.rtt + ' ms');
	return best;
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
// callbacks. WebRTC rebases media time per consumer, so RTP time is the stable key.
// A frame can arrive before Chromium provides its metadata, so retain its media timestamp then.
export const frameId = (rtpTimestamp, timestamp) => rtpTimestamp ?? timestamp / 100;

// Find when a frame was shown. Callbacks round media time to either step beside it.
const lookup = (shown, id) => shown.get(Math.floor(id)) ?? shown.get(Math.ceil(id));

// Give every decoded frame one presentation time, in order. Callbacks coalesce,
// so a frame without its own takes the last observed delay after delivery, no
// later than the next observed frame that replaced it.
export function presented(frames, shown) {
	const times = frames.map(({ id }) => lookup(shown, id));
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
	const intervals = [];
	for (let i = 0; i < 30; ++i) {
		const time = await frame();
		intervals.push(time - previous);
		previous = time;
	}
	const interval = median(intervals);
	if (!(interval > 0)) throw Error('unknown display refresh interval');
	return interval;
}

// Chromium reports the target display time independently of when the callback runs.
export function composited({ presentationTime, expectedDisplayTime }) {
	return { at: expectedDisplayTime, feedback: expectedDisplayTime - presentationTime };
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
		const { at, feedback: reported } = composited(frame);
		const id = Math.round(frameId(frame.rtpTimestamp, frame.mediaTime * 1e6));
		if (!shown.has(id)) shown.set(id, performance.timeOrigin + at);
		presented_frames = frame.presentedFrames;
		feedback.push(reported);
		screen.requestVideoFrameCallback(observe);
	});
	// The processor taps audio as Chromium fills the output device's buffers.
	// A context on the same default device reports how long they take to play.
	const device = new AudioContext();
	await output.ready;
	const attached = new Set();
	return {
		// Everything before this call is lost, so attach the moment a track
		// arrives. Nothing here waits, or the track would play on unread. WebRTC
		// audio is always 48 kHz.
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
			const scanout_ms = !feedback.length ? 0 : scanout(display_feedback_ms, refresh_ms);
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
					estimated_frames: video.filter(({ id }) => lookup(shown, id) === undefined).length,
				},
			};
		},
	};
}

// AudioContext timestamps already include the output delay. Keep the samples
// from before the first confirmed reading, but cut preroll before the sender's origin.
async function tapSpeaker(root) {
	const { context } = root;
	await context.audioWorklet.addModule(new URL('./tap.mjs', import.meta.url));
	const tap = new AudioWorkletNode(context, 'speaker', { numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit' });
	const clock = new SpeakerClock();
	const blocks = [];
	let first, audio_output_ms;
	let samples = 0;
	tap.onprocessorerror = () => { throw Error('speaker tap failed'); };
	tap.port.onmessage = ({ data }) => {
		first ??= data.time;
		// The first confirmed mark names sample zero, later ones name this quantum.
		clock.read(context.getOutputTimestamp(), clock.running ? data.time : first, samples);
		if (context.state === 'running' && context.outputLatency > 0) audio_output_ms = context.outputLatency * 1000;
		blocks.push(Int16Array.from(data.samples, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32768)))));
		samples += data.samples.length;
	};
	root.connect(tap);
	function stop() {
		tap.port.onmessage = null;
		root.disconnect(tap);
	}
	async function save(origin_ms, base) {
		if (!clock.running || !audio_output_ms) throw Error('unknown speaker timing');
		const audio = [];
		const perMs = context.sampleRate / 1000;
		const marks = clock.marks;
		let cut;
		for (const [i, { sample, at }] of marks.entries()) {
			const start = base + at;
			const skip = Math.max(0, Math.ceil((origin_ms - start) * perMs));
			if (sample + skip >= (marks[i + 1]?.sample ?? samples)) continue;
			cut ??= sample + skip;
			audio.push({ sample: sample + skip - cut, capture_ms: start + skip / perMs });
		}
		const body = new Blob(blocks).slice((cut ?? samples) * 2);
		const start = cut ?? samples;
		let non_silent = false;
		let seen = 0;
		for (const block of blocks) {
			const from = Math.max(0, start - seen);
			for (let i = from; i < block.length; i++) {
				if (Math.abs(block[i]) > 32) { non_silent = true; break; }
			}
			if (non_silent) break;
			seen += block.length;
		}
		const response = await fetch('pcm', { method: 'POST', body });
		if (!response.ok) throw Error('pcm: ' + response.status);
		const speaker_withdrawn_ms = clock.withdrawals
			.filter(({ at }) => base + at >= origin_ms)
			.reduce((total, { ms }) => total + ms, 0);
		return { audio, audio_output_ms, speaker_withdrawn_ms, non_silent };
	}
	return { stop, save };
}

// The player paints a canvas itself. Copy the native pixels now and timestamp
// the next display refresh independently of how long the upload takes.
export async function captureCanvas() {
	const refresh_ms = await refreshInterval();
	const output = worker('canvas');
	await output.ready;
	const paints = [];
	const refreshes = [];
	let speaker;
	return {
		async listen(root) {
			speaker = await tapSpeaker(root);
		},
		paint(frame) {
			const { width, height } = frame.visibleRect;
			const copy = frame.clone();
			output.thread.postMessage({ command: 'attach', frame: copy }, [copy]);
			const painted = performance.now();
			const tick = new Promise(requestAnimationFrame);
			const refresh = tick.then((at) => {
				// rAF reports the frame start even if the main thread stalled.
				// Skip whole missed refreshes and any refresh open before paint.
				const missed = Math.max(0, Math.floor((performance.now() - at) / refresh_ms));
				return at + Math.max(0, Math.ceil((painted - 0.1 - at) / refresh_ms), missed) * refresh_ms;
			});
			if (paints.length % 30 === 0)
				refreshes.push(tick.then(async (first) => (await new Promise(requestAnimationFrame)) - first));
			paints.push({ width, height, refresh });
		},
		async stop(origin_ms, offset) {
			const base = performance.timeOrigin + offset;
			speaker.stop();
			output.thread.postMessage({ command: 'stop' });
			const { count } = await output.finished;
			const times = await Promise.all(paints.map(({ refresh }) => refresh));
			const { audio, non_silent, ...sound } = await speaker.save(origin_ms, base);
			if (count !== paints.length) throw Error(`captured ${count} of ${paints.length} canvas paints`);
			// Canvas has no compositor feedback. Add one measured refresh for scanout.
			const scanout_ms = count ? refresh_ms : 0;
			let previous = -Infinity;
			const video = paints.map(({ width, height }, i) => {
				previous = Math.max(base + times[i] + scanout_ms, previous + 0.001);
				return { capture_ms: previous, width, height };
			});
			const presented_frames = new Set(times).size;
			return {
				timestamps: { origin_ms, video, audio },
				presentation: {
					...sound, refresh_ms, playing_refresh_ms: median(await Promise.all(refreshes)) ?? null,
					display_feedback_ms: null, scanout_ms, decoded_frames: count,
					presented_frames, estimated_frames: count - presented_frames,
				},
				non_silent,
			};
		},
	};
}

// Keep voice pacing and reads off the signaling thread. A worker can fail while
// the page is waiting on the other endpoint, so fail the whole page immediately.
function voiceWorker(handlers, streams) {
	const thread = new Worker(new URL('./voice-track.mjs', import.meta.url), { type: 'module' });
	thread.onerror = (event) => reportError(Error(event.message));
	thread.onmessage = ({ data }) => {
		if (data.error) return reportError(Error(data.error));
		for (const [key, value] of Object.entries(data)) handlers[key].resolve(value);
	};
	thread.postMessage(streams, Object.values(streams));
	return thread;
}

// Load the clip before dialing. A live microphone sends silence until play().
export async function voiceSource() {
	const response = await fetch('clip');
	if (!response.ok) throw Error('clip download failed');
	const pcm = new Int16Array((await response.arrayBuffer()).slice(44));
	const track = new MediaStreamTrackGenerator({ kind: 'audio' });
	const ready = Promise.withResolvers();
	const started = Promise.withResolvers();
	const handoffs = Promise.withResolvers();
	const thread = voiceWorker({ ready, started, handoffs }, { writable: track.writable });
	await ready.promise;
	return {
		track,
		play() {
			thread.postMessage({ pcm }, [pcm.buffer]);
			return started.promise;
		},
		handoffs: handoffs.promise,
	};
}

export function voiceCapture(track) {
	// Match the two-second Voice drain allowance in 10 ms blocks.
	const { readable } = new MediaStreamTrackProcessor({ track, maxBufferSize: 200 });
	const first = Promise.withResolvers();
	const blocks = Promise.withResolvers();
	voiceWorker({ first, blocks }, { readable });
	return {
		started: first.promise,
		stop() {
			track.stop();
			return blocks.promise;
		},
	};
}

// Cut preroll on the worker clock, then place the tap on CLOCK_MONOTONIC.
// The caller's speaker plays later. The agent feeds a recognizer directly.
export async function uploadVoiceCapture(blocks, origin, shift, output) {
	const presentation = output && { audio_output_ms: output.outputLatency * 1000 };
	if (output && (output.state !== 'running' || !(presentation.audio_output_ms > 0))) throw Error('unknown audio output latency');
	const { audio, pcm } = recording(blocks, origin);
	const response = await fetch('capture', { method: 'POST', body: pcm });
	if (!response.ok) throw Error('capture upload failed');
	return {
		audio: audio.map(({ sample, capture_ms }) => ({ sample, capture_ms: capture_ms + (presentation?.audio_output_ms ?? 0) + shift })),
		presentation,
	};
}
