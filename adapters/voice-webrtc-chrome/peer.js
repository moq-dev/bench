import { recording } from './audio.mjs';
import { bufferWaits, conversation, currentPath, encodedBytes, features, pinCandidate, requestNack, sample, settled } from './webrtc-stats.mjs';

// The deepest queue in voice-epoch-1 (cellular-deep) holds 2 s.
const TAIL_MS = 2000;
const SETTLE_MS = 8000;
// Workers and the page each start performance.now() at their own origin.
const now = () => performance.timeOrigin + performance.now();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function worker(handlers) {
	const thread = new Worker(new URL('./track.mjs', import.meta.url), { type: 'module' });
	thread.onerror = (event) => reportError(Error(event.message));
	thread.onmessage = ({ data }) => {
		if (data.error) return reportError(Error(data.error));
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

globalThis.run = async ({ role, tuned, min_latency_ms, endpoint, cold, aec, clip_ms, peer_clip_ms, offset }) => {
	const caller = role === 'caller';
	// The host placed performance.now() on its CLOCK_MONOTONIC.
	const shift = offset - performance.timeOrigin;
	const stamp = (time) => time + shift;
	const pcm = new Int16Array((await (await fetch('clip')).arrayBuffer()).slice(44));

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
	let requestRecovery = () => reportError(Error('connection failed'));
	let connected = Promise.withResolvers();
	pc.onconnectionstatechange = () => {
		states.push({ monotonic_ms: stamp(now()), state: pc.connectionState });
		if (pc.connectionState === 'connected') connected.resolve();
		if (caller && ['disconnected', 'failed'].includes(pc.connectionState)) requestRecovery();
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
		return { type, ...pinCandidate(sdp) };
	}
	const negotiated = () => features(pc.localDescription.sdp, pc.remoteDescription.sdp);

	let spoken;
	async function speak() {
		({ origin: spoken } = await input.play(pcm));
		await signal('utterance', { origin_ms: stamp(spoken) });
	}

	const local = [];
	if (caller) {
		timing.start = now();
		// A cold caller speaks while dialing, so setup counts against its first words.
		if (cold) speak().catch(reportError);
		const remote = await exchange('/offer');
		const { sdp } = pinCandidate(remote.sdp, endpoint);
		pc.addTrack(track);
		await pc.setRemoteDescription({ type: 'offer', sdp });
		prefer();
		const answer = await describe(() => pc.createAnswer());
		local.push(answer.address);
		await exchange('/answer', answer);
	} else {
		pc.addTrack(track);
		prefer();
		const localOffer = await describe(() => pc.createOffer());
		local.push(localOffer.address);
		await offer(localOffer);
		await pc.setRemoteDescription(await answer());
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
	const canReply = Promise.withResolvers();
	let atEnd;
	let polling = true;
	const poll = (async () => {
		while (polling) {
			const stats = await pc.getStats();
			const pair = currentPath(stats);
			if (pair && JSON.stringify(pair) !== JSON.stringify(pairs.at(-1)?.pair))
				pairs.push({ monotonic_ms: stamp(now()), pair });
			trace.push({ monotonic_ms: stamp(now()), ...sample(stats, ({ type }) => (type === 'outbound-rtp' ? 'sent' : 'received')) });
			if (caller && !aec && spoken !== undefined && now() >= spoken + clip_ms) {
				const packets = trace.at(-1).received?.packetsReceived;
				atEnd ??= packets;
				if (packets > atEnd) canReply.resolve();
			}
			await sleep(100);
		}
	})();
	poll.catch(reportError);

	// The standard recovery from a dead path: an ICE restart from the moved side.
	let restarts = 0;
	async function recover() {
		connected = Promise.withResolvers();
		let offer;
		// The old address goes before the new one arrives. Gather until it has.
		while (!offer) {
			pc.restartIce();
			offer = await describe(() => pc.createOffer(), 500);
		}
		const answer = await exchange('/restart', offer);
		await pc.setRemoteDescription({ type: 'answer', sdp: answer.sdp });
		++restarts;
		await connected.promise;
	}
	let recovery;
	requestRecovery = () => {
		if (recovery) return recovery;
		if (restarts) return reportError(Error('multiple ICE restarts'));
		recovery = recover().catch(reportError).finally(() => { recovery = undefined; });
		return recovery;
	};
	async function follow() {
		const offer = await restartOffer();
		await pc.setRemoteDescription({ type: 'offer', sdp: offer.sdp });
		const answer = await describe(() => pc.createAnswer());
		local.push(answer.address);
		await restartAnswer(answer);
		++restarts;
	}

	// Both microphones are live before anyone speaks, as on a real call. A cold
	// caller is already talking.
	const opened = now();
	if (!cold) while (now() < opened + SETTLE_MS && !settled(trace)) await sleep(100);
	const settle_ms = now() - opened;

	let origin;
	if (caller) {
		await signaled('listening');
		if (aec) {
			// The room speaks for the caller once it hears the agent.
			await signal('turn');
			spoken = (await signaled('utterance')).origin_ms - shift;
		} else if (!cold) {
			await speak();
		}
		await sleep(spoken + clip_ms + TAIL_MS - now());
		if (!aec) {
				// Prefer received-RTP progress, but never let a silent reverse path
				// prevent the caller from signaling the turn.
				await Promise.race([canReply.promise, sleep(SETTLE_MS)]);
			await recovery;
			await signal('turn');
		}
		origin = (await signaled('reply')).origin_ms - shift;
		const ended = Math.max(origin + peer_clip_ms + min_latency_ms, spoken + clip_ms);
		// In `aec` the last speech or echo still has to cross the uplink.
		await sleep(ended + (aec ? min_latency_ms : 0) + TAIL_MS - now());
	} else {
		follow().catch(reportError);
		await signal('listening');
		await signaled('turn');
		const reply = await input.play(pcm);
		// The reply counts from its first hand-off, 20 ms into the track's own origin.
		await signal('reply', { origin_ms: stamp(reply.handoff) });
		origin = (await signaled('utterance')).origin_ms - shift;
		await signaled('finish');
	}
	polling = false;
	await poll;
	const live = conversation(await pc.getStats());
	const applied = receiver.jitterBufferTarget;
	const final = negotiated();
	const presentation = device && { audio_output_ms: device.outputLatency * 1000 };
	if (device && !(device.state === 'running' && presentation.audio_output_ms > 0)) throw Error('unknown audio output latency');
	// A stopped track starves the speaker, which the room takes for a failure.
	if (aec) await stopRoom();
	const blocks = await recorder.stop();
	if (caller) await signal('finish');
	const upload = recording(blocks, origin);
	if (!aec && !(await fetch('capture', { method: 'POST', body: upload.pcm })).ok) throw Error('capture upload failed');
	return {
		origin_ms: stamp(origin),
		audio: upload.audio.map(({ sample, capture_ms }) => ({ sample, capture_ms: stamp(capture_ms + (presentation?.audio_output_ms ?? 0)) })),
		live, encoded_bytes: encodedBytes([live.sent]), received_bytes: encodedBytes([live.received]), local, pairs, trace, states, restarts, applied, settings,
		features: agreed,
		renegotiated: JSON.stringify(final) !== JSON.stringify(agreed),
		buffer_wait_ms: bufferWaits(trace),
		tts_handoff_ms: caller ? undefined : (await input.handoffs).map(stamp),
		settle_ms, presentation,
		connect_ms: caller ? {
			ice: timing.ice - timing.start,
			connected: timing.connected - timing.start,
			first_playout: timing.playout - timing.start,
		} : undefined,
	};
};
