import { recording } from './audio.mjs';
import { features, requestNack, route } from './sdp.mjs';
import { bufferWaits, observe, sample, selected, settled } from './stats.mjs';

// The deepest queue in voice-epoch-1 (cellular-deep) holds 2 s.
const TAIL_MS = 2000;
const SETTLE_MS = 8000;
// Workers and the page each start performance.now() at their own origin.
const now = () => performance.timeOrigin + performance.now();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function call(path, body) {
	const response = await fetch(path, body === undefined ? {} : { method: 'POST', body });
	if (!response.ok) throw Error(`${path}: ${response.status}`);
	return response;
}
const post = (name, value = {}) => call('signal/' + name, JSON.stringify(value));
const wait = async (name) => (await call('signal/' + name)).json();

// Map this page's clock onto the host's CLOCK_MONOTONIC by the tightest round trip.
async function monotonic() {
	let best = { rtt: Infinity };
	for (let i = 0; i < 50; ++i) {
		const start = now();
		const host = Number(await (await call('clock')).text());
		const rtt = now() - start;
		if (rtt < best.rtt) best = { rtt, offset: host - start - rtt / 2 };
	}
	return best;
}

function worker(handlers) {
	const thread = new Worker(new URL('./track.mjs', import.meta.url), { type: 'module' });
	thread.onerror = (event) => fail(Error(event.message));
	thread.onmessage = ({ data }) => {
		if (data.error) return fail(Error(data.error));
		for (const [key, value] of Object.entries(data)) handlers[key].resolve(value);
	};
	return thread;
}

// A live track that stays silent until its clip plays.
function source() {
	const track = new MediaStreamTrackGenerator({ kind: 'audio' });
	const handlers = { started: Promise.withResolvers(), handoffs: Promise.withResolvers() };
	const thread = worker(handlers);
	thread.postMessage({ writable: track.writable }, [track.writable]);
	return {
		track,
		play(pcm) {
			thread.postMessage({ pcm });
			return handlers.started.promise;
		},
		handoffs: handlers.handoffs.promise,
	};
}

function capture(track) {
	const { readable } = new MediaStreamTrackProcessor({ track, maxBufferSize: 200 });
	const handlers = { first: Promise.withResolvers(), blocks: Promise.withResolvers() };
	worker(handlers).postMessage({ readable }, [readable]);
	return {
		started: handlers.first.promise,
		stop() {
			track.stop();
			return handlers.blocks.promise;
		},
	};
}

async function run() {
	const config = await (await call('config')).json();
	const { role, tuned, min_latency_ms, endpoint, rebind, cold, aec, clip_ms, peer_clip_ms } = config;
	const caller = role === 'caller';
	const clock = await monotonic();
	const stamp = (time) => time + clock.offset;
	const pcm = new Int16Array(await (await call('clip')).arrayBuffer());

	// Microphone permission is what makes Chromium enumerate the veth host
	// candidate. Outside the AEC scenario the device itself is never sent.
	// Stock calls keep every browser default. Speech recognition wants the echo
	// gone without noise suppression or gain control reshaping the words.
	const processing = tuned ? { echoCancellation: true, noiseSuppression: false, autoGainControl: false } : true;
	const microphone = await navigator.mediaDevices.getUserMedia({ audio: processing });
	const input = aec ? undefined : source();
	const [track] = input ? [input.track] : microphone.getAudioTracks();
	if (input) for (const item of microphone.getTracks()) item.stop();
	const settings = aec ? track.getSettings() : undefined;

	const pc = new RTCPeerConnection();
	const incoming = Promise.withResolvers();
	pc.ontrack = ({ track, receiver }) => {
		// jitterBufferTarget sets a minimum playout floor only, never a skip cap.
		if (tuned && min_latency_ms > 0) receiver.jitterBufferTarget = min_latency_ms;
		incoming.resolve({ track, receiver });
	};
	const timing = {};
	const states = [];
	const restart = Promise.withResolvers();
	let connected = Promise.withResolvers();
	pc.onconnectionstatechange = () => {
		states.push({ monotonic_ms: stamp(now()), state: pc.connectionState });
		if (pc.connectionState === 'connected') connected.resolve();
		if (['disconnected', 'failed'].includes(pc.connectionState)) restart.resolve();
		// ICE recovers from a disconnect by itself once a blackout ends.
		if (pc.connectionState === 'failed' && !rebind) fail(Error('connection failed'));
	};
	pc.oniceconnectionstatechange = () => {
		if (pc.iceConnectionState === 'connected') timing.ice ??= now();
	};

	const transceiver = () => pc.getTransceivers()[0];
	function prefer() {
		if (!tuned) return;
		const { codecs } = RTCRtpReceiver.getCapabilities('audio');
		const pick = (mime) => codecs.filter((codec) => codec.mimeType.toLowerCase() === mime);
		if (!pick('audio/red').length) throw Error('Chromium does not support audio/red');
		transceiver().setCodecPreferences([...pick('audio/red'), ...pick('audio/opus')]);
	}
	// Return this side's description once its veth candidate is known. The TCP
	// candidates behind it have no use here and would only delay a cold connect.
	async function describe(create, timeout) {
		const found = new Promise((resolve) => {
			pc.onicecandidate = ({ candidate }) => candidate?.protocol === 'udp' && resolve(true);
		});
		const description = await create();
		if (tuned) description.sdp = requestNack(description.sdp);
		await pc.setLocalDescription(description);
		if (!(await (timeout ? Promise.race([found, sleep(timeout)]) : found))) return;
		const { type, sdp } = pc.localDescription;
		return { type, ...route(sdp) };
	}
	const negotiated = () => features(pc.localDescription.sdp, pc.remoteDescription.sdp);

	let spoken;
	async function speak() {
		({ origin: spoken } = await input.play(pcm));
		await post('utterance', { origin_ms: stamp(spoken) });
	}

	const local = [];
	if (caller) {
		const offer = await wait('offer');
		timing.start = now();
		// A cold caller speaks while dialing, so setup counts against its first words.
		if (cold) speak().catch(fail);
		const { sdp } = route(offer.sdp, endpoint);
		pc.addTrack(track);
		await pc.setRemoteDescription({ type: 'offer', sdp });
		prefer();
		const answer = await describe(() => pc.createAnswer());
		local.push(answer.address);
		await post('answer', answer);
	} else {
		pc.addTrack(track);
		prefer();
		const offer = await describe(() => pc.createOffer());
		local.push(offer.address);
		await post('offer', offer);
		await call('ready', offer.address);
		await pc.setRemoteDescription(await wait('answer'));
	}
	await connected.promise;
	timing.connected = now();

	const { track: heard, receiver } = await incoming.promise;
	// A target alone fills the buffer by stretching live speech at about 40 ms/s.
	// Pre-fill only when a non-zero playout floor is requested on an already-connected call.
	if (tuned && !cold && min_latency_ms > 0) await sleep(min_latency_ms);
	// Chromium decodes remote audio only while something plays it.
	const speaker = new Audio();
	speaker.srcObject = new MediaStream([heard]);
	await speaker.play();
	const recorder = capture(heard);
	// The processor taps audio as Chromium fills the output device's buffers. A
	// context on that device reports how long they take. The echo room taps later,
	// and the agent feeds a recognizer instead of a speaker.
	const device = caller && !aec ? new AudioContext() : undefined;
	await recorder.started;
	timing.playout = now();
	const agreed = negotiated();
	if (tuned && !(agreed.red && agreed.inband_fec)) throw Error('RED and in-band FEC were not negotiated');

	const pairs = [];
	const trace = [];
	let polling = true;
	const poll = (async () => {
		while (polling) {
			const stats = await pc.getStats();
			const pair = selected(stats);
			if (pair && JSON.stringify(pair) !== JSON.stringify(pairs.at(-1)?.pair))
				pairs.push({ monotonic_ms: stamp(now()), pair });
			trace.push({ monotonic_ms: stamp(now()), ...sample(stats) });
			await sleep(100);
		}
	})();
	poll.catch(fail);

	// The standard recovery from a dead path: an ICE restart from the moved side.
	let restarts = 0;
	async function recover() {
		await restart.promise;
		connected = Promise.withResolvers();
		if (caller) {
			let offer;
			// The old address goes before the new one arrives. Gather until it has.
			while (!offer) {
				pc.restartIce();
				offer = await describe(() => pc.createOffer(), 500);
			}
			await post('restart-offer', offer);
			const answer = await wait('restart-answer');
			await pc.setRemoteDescription({ type: 'answer', sdp: answer.sdp });
		}
		++restarts;
		await connected.promise;
	}
	async function follow() {
		const offer = await wait('restart-offer');
		await pc.setRemoteDescription({ type: 'offer', sdp: offer.sdp });
		const answer = await describe(() => pc.createAnswer());
		local.push(answer.address);
		await post('restart-answer', answer);
		++restarts;
	}

	// Both microphones are live before anyone speaks, as on a real call. A cold
	// caller is already talking.
	const opened = now();
	if (!cold) while (now() < opened + SETTLE_MS && !settled(trace)) await sleep(100);
	const settle_ms = now() - opened;

	let origin;
	if (caller) {
		await wait('listening');
		if (aec) {
			// The room speaks for the caller once it hears the agent.
			await post('turn');
			spoken = (await wait('utterance')).origin_ms - clock.offset;
		} else if (!cold) {
			await speak();
		}
		if (rebind) await recover();
		await sleep(spoken + clip_ms + TAIL_MS - now());
		if (!aec) await post('turn');
		origin = (await wait('reply')).origin_ms - clock.offset;
		const ended = Math.max(origin + peer_clip_ms + min_latency_ms, spoken + clip_ms);
		// In `aec` the last speech or echo still has to cross the uplink.
		await sleep(ended + (aec ? min_latency_ms : 0) + TAIL_MS - now());
	} else {
		if (rebind) follow().catch(fail);
		await post('listening');
		await wait('turn');
		const reply = await input.play(pcm);
		// The reply counts from its first hand-off, 10 ms into the track's own origin.
		await post('reply', { origin_ms: stamp(reply.handoff) });
		origin = (await wait('utterance')).origin_ms - clock.offset;
		await wait('finish');
	}
	polling = false;
	await poll;
	const live = await observe(pc);
	const applied = receiver.jitterBufferTarget;
	const final = negotiated();
	const presentation = device && { audio_output_ms: device.outputLatency * 1000 };
	if (device && !(device.state === 'running' && presentation.audio_output_ms > 0)) throw Error('unknown audio output latency');
	const blocks = await recorder.stop();
	if (caller) await post('finish');
	const upload = recording(blocks, origin);
	await call('capture', new Blob([upload.pcm]));
	await post('done-' + role, {
		origin_ms: stamp(origin),
		audio: upload.audio.map(({ sample, capture_ms }) => ({ sample, capture_ms: stamp(capture_ms + (presentation?.audio_output_ms ?? 0)) })),
		live, local, pairs, trace, states, restarts, applied, settings,
		features: agreed,
		renegotiated: JSON.stringify(final) !== JSON.stringify(agreed),
		buffer_wait_ms: bufferWaits(trace),
		tts_handoff_ms: caller ? undefined : (await input.handoffs).map(stamp),
		clock_rtt_ms: clock.rtt, settle_ms, presentation,
		connect_ms: caller ? {
			ice: timing.ice - timing.start,
			connected: timing.connected - timing.start,
			first_playout: timing.playout - timing.start,
		} : undefined,
	});
}

function fail(error) {
	void call('error', String(error?.stack ?? error));
}
window.onunhandledrejection = ({ reason }) => fail(reason);
run().catch(fail);
