import { uploadVoiceCapture, voiceCapture, voiceSource } from './media.mjs';
import { bufferWaits, conversation, currentPath, encodedBytes, features, pinCandidate, redMedia, requestNack, sample, settled } from './webrtc-stats.mjs';

// Keep recording for the original 2 s drain allowance after speech ends.
const TAIL_MS = 2000;
const SETTLE_MS = 8000;
// Workers and the page each start performance.now() at their own origin.
const now = () => performance.timeOrigin + performance.now();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

globalThis.run = async ({ role, epoch, tuned, min_latency_ms, endpoint, cold, aec, clip_ms, peer_clip_ms, offset, recovery_timeout_ms }) => {
	const caller = role === 'caller';
	// The host placed performance.now() on its CLOCK_MONOTONIC.
	const shift = offset - performance.timeOrigin;
	const stamp = (time) => time + shift;

	// Microphone permission is what makes Chromium enumerate the veth host
	// candidate. Outside the AEC scenario the device itself is never sent.
	// Stock calls keep every browser default. Speech recognition wants the echo
	// gone without noise suppression or gain control reshaping the words.
	const processing = tuned ? { echoCancellation: true, noiseSuppression: false, autoGainControl: false } : true;
	const microphone = await navigator.mediaDevices.getUserMedia({ audio: processing });
	const input = aec ? undefined : await voiceSource();
	const [track] = input ? [input.track] : microphone.getAudioTracks();
	if (input) for (const item of microphone.getTracks()) item.stop();
	// The room track is the measured microphone in AEC. Keep Epoch 3's ordinary synthetic rows
	// unchanged, where no microphone settings participate in the media path.
	const settings = aec ? track.getSettings() : undefined;

	const pc = new RTCPeerConnection();
	const incoming = Promise.withResolvers();
	pc.ontrack = ({ track, receiver }) => {
		// jitterBufferTarget sets a minimum playout floor only, never a skip cap.
		if (tuned && min_latency_ms > 0) receiver.jitterBufferTarget = min_latency_ms;
		incoming.resolve({ track, receiver, red: tuned ? redMedia(receiver) : undefined });
	};
	const timing = {};
	const states = [];
	const restart = Promise.withResolvers();
	let connected = Promise.withResolvers();
	pc.onconnectionstatechange = () => {
		states.push({ monotonic_ms: stamp(now()), state: pc.connectionState });
		if (pc.connectionState === 'connected') connected.resolve();
		if (['disconnected', 'failed'].includes(pc.connectionState)) restart.resolve();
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
		({ origin: spoken } = await input.play());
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

	const { track: heard, receiver, red } = await incoming.promise;
	// A target alone fills the buffer by stretching live speech at about 40 ms/s.
	// Pre-fill only when a non-zero playout floor is requested on an already-connected call.
	if (tuned && !cold && min_latency_ms > 0) await sleep(min_latency_ms);
	// Chromium decodes remote audio only while something plays it.
	const speaker = new Audio();
	speaker.srcObject = new MediaStream([heard]);
	await speaker.play();
	const recorder = voiceCapture(heard);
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
	// The agent sends silence continuously. Its RTP proves the return path
	// survived the end of the utterance, even before ICE notices a dead pair.
	const canReply = Promise.withResolvers();
	// The last stats from a live path. A dead one no longer names its route.
	let alive;
	let atEnd;
	let polling = true;
	const poll = (async () => {
		while (polling) {
			const stats = await pc.getStats();
			const pair = currentPath(stats);
			if (epoch >= 4 && ['connected', 'completed'].includes(pc.iceConnectionState)) alive = stats;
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
	let gaveUp = false;
	let exchanging;
	async function recover() {
		await restart.promise;
		if (gaveUp) return;
		connected = Promise.withResolvers();
		let offer;
		// The old address goes before the new one arrives. Gather until it has.
		while (!offer) {
			pc.restartIce();
			offer = await describe(() => pc.createOffer(), 500);
			if (gaveUp) return;
		}
		exchanging = exchange('/restart', offer);
		const answer = await exchanging;
		await pc.setRemoteDescription({ type: 'answer', sdp: answer.sdp });
		++restarts;
		await connected.promise;
	}
	async function follow() {
		const offer = await restartOffer();
		if (!offer) return;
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
	// Whether the turn never got through, so that nobody replies.
	let outage = false;
	if (caller) {
		await signaled('listening');
		if (aec) {
			// The room speaks for the caller once it hears the agent.
			await signal('turn');
			spoken = (await signaled('utterance')).origin_ms - shift;
		} else if (!cold) {
			await speak();
		}
		recover().catch(reportError);
		await sleep(spoken + clip_ms + TAIL_MS - now());
		if (!aec) {
			// `recover` replaces `connected`, so read it only once the return path works.
			const arrived = canReply.promise.then(() => connected.promise).then(() => true);
			if (epoch >= 4) {
				const deadline = spoken + clip_ms + recovery_timeout_ms;
				outage = !(await Promise.race([arrived, sleep(deadline - now()).then(() => false)]));
				gaveUp = outage;
				// A restart the agent already has must not be cut off halfway.
				if (outage) await exchanging;
			} else {
				await arrived;
			}
			await signal('turn', { outage });
		}
		if (outage) {
			origin = spoken;
		} else {
			origin = (await signaled('reply')).origin_ms - shift;
			const ended = Math.max(origin + peer_clip_ms + min_latency_ms, spoken + clip_ms);
			// In `aec` the last speech or echo still has to cross the uplink.
			await sleep(ended + (aec ? min_latency_ms : 0) + TAIL_MS - now());
		}
	} else {
		const following = follow();
		following.catch(reportError);
		await signal('listening');
		({ outage = false } = await signaled('turn'));
		if (!outage) {
			const reply = await input.play();
			// The reply counts from the hand-off of its first complete 20 ms chunk.
			await signal('reply', { origin_ms: stamp(reply.handoff) });
		}
		origin = (await signaled('utterance')).origin_ms - shift;
		await signaled('finish');
		await following;
	}
	polling = false;
	await poll;
	const last = await pc.getStats();
	const live = conversation(outage ? alive : last);
	// The path is as it was, but the counters ran on.
	if (outage) for (const way of ['sent', 'received']) live[way] = last.get(live[way].id) ?? live[way];
	if (red) await red.flush();
	const red_media = red?.(live.received);
	const applied = receiver.jitterBufferTarget;
	const final = negotiated();
	// A stopped track starves the speaker, which the room takes for a failure.
	if (aec) await stopRoom();
	const blocks = await recorder.stop();
	if (caller) await signal('finish');
	// The track plays silence until a reply. Without one, there is no reply to capture.
	const reply = caller && outage ? [] : blocks;
	const { audio, presentation } = aec ? {} : await uploadVoiceCapture(reply, origin, shift, device);
	return {
		origin_ms: stamp(origin), audio,
		live, red_media, encoded_bytes: encodedBytes([live.sent]), received_bytes: encodedBytes([live.received]), local, pairs, trace, states, restarts, applied, settings,
		features: agreed,
		renegotiated: JSON.stringify(final) !== JSON.stringify(agreed),
		buffer_wait_ms: bufferWaits(trace),
		tts_handoff_ms: caller ? undefined : outage ? [] : (await input.handoffs).map(stamp),
		settle_ms, presentation,
		connect_ms: caller ? {
			ice: timing.ice - timing.start,
			connected: timing.connected - timing.start,
			first_playout: timing.playout - timing.start,
		} : undefined,
	};
};
