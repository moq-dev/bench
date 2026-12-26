// Run one endpoint's page. Signaling crosses between the roles as files in the control directory.
import { appendFileSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { calibrate, monotonic, open, openRoom, publish, published, writeWav } from '../chromium/driver.mjs';

const HERE = import.meta.dirname;
const EVENTS = { utterance: 'utterance_started', reply: 'first_audio' };
const [, , path, observed] = process.argv;
const config = JSON.parse(readFileSync(path, 'utf8'));
const caller = config.role === 'caller';
const [clip, peerClip] = caller ? [config.uplink, config.downlink] : [config.downlink, config.uplink];
const wav = join(config.output_dir, caller ? 'downlink.wav' : 'audio.wav');
const durationOf = (path) => (statSync(path).size - 44) / 96;

const room = config.impulse && (await openRoom(path));
let heard;

async function signal(name, value) {
	const interrupted = name === 'turn' && room?.command('interrupt');
	publish(join(config.control_dir, name), value);
	if (EVENTS[name]) {
		// Record an anchor once the host clock has reached it.
		await sleep(Math.max(0, value.origin_ms - monotonic()));
		appendFileSync(config.events_out, JSON.stringify({ event: EVENTS[name], monotonic_ms: value.origin_ms }) + '\n');
	}
	// The room speaks for the caller, on its own schedule.
	if (interrupted) await signal('utterance', { origin_ms: (await interrupted).origin });
}

const { page, close, call, version } = await open({
	role: config.role,
	page: join(HERE, 'peer.js'),
	files: { 'track.mjs': join(HERE, 'track.mjs'), clip },
	uploads: { capture: async (request) => writeWav(wav, Buffer.concat(await request.toArray())) },
	room,
});
try {
	await page.exposeFunction('signal', signal);
	await page.exposeFunction('signaled', (name) => published(join(config.control_dir, name),
		name === 'restart-offer' && join(config.control_dir, 'finish')));
	await page.exposeFunction('ready', (address) => void process.stdout.write(JSON.stringify({ ready: address }) + '\n'));
	// The far end as the room heard it, not as the page decoded it.
	await page.exposeFunction('stopRoom', async () => void ({ audio: heard } = await room.command('stop')));
	const { rtt, offset } = await calibrate(page);
	const { origin_ms, audio, ...result } = await call('run', {
		role: config.role, tuned: config.adapter === 'webrtc-chrome-tuned',
		min_latency_ms: config.min_latency_ms, endpoint: config.impairment_endpoint,
		cold: config.call_mode === 'cold-connect', aec: Boolean(room),
		clip_ms: durationOf(clip), peer_clip_ms: durationOf(peerClip), offset,
	});
	writeFileSync(join(config.output_dir, caller ? 'downlink_timestamps.json' : 'timestamps.json'), JSON.stringify({ origin_ms, audio: heard ?? audio }));
	publish(observed, {
		...result, clock_rtt_ms: rtt, chromium: version,
		...(room && { presentation: { device: 'room' }, room: { gain: config.gain, render_tap_ms: durationOf(wav) } }),
	});
} finally {
	await close();
	room?.close();
}
