// A single-use room and key in the SFU role's private network namespace.
import { spawn } from 'node:child_process';
import { createHmac, randomBytes } from 'node:crypto';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

export const HOST = '127.0.0.1';
export const PORT = 7880;
const UDP = 7882;

export function mintToken(key, identity, grants = {}, lifetime = 300) {
	const encode = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
	const claims = { iss: 'bench', sub: identity, exp: Math.floor(Date.now() / 1000) + lifetime, video: { room: 'bench', ...grants } };
	const body = encode({ alg: 'HS256', typ: 'JWT' }) + '.' + encode(claims);
	return body + '.' + createHmac('sha256', key).update(body).digest('base64url');
}

// Voice signals over the veth and gathers only that address for media.
// A/V proxies signaling to loopback and allows the local client to use either address.
export async function startLiveKit({ ip, voice, fail = () => {}, command = 'livekit-server', defer }) {
	const key = randomBytes(32).toString('hex');
	const settings = {
		port: PORT, bind_addresses: voice ? [HOST, ip] : [HOST], keys: { bench: key },
		logging: { json: true, level: voice ? 'debug' : 'info' },
		rtc: {
			udp_port: UDP, tcp_port: 0, use_external_ip: false,
			...(!voice && { use_ice_lite: true, enable_loopback_candidate: true }),
			ips: { includes: (voice ? [ip] : [HOST, ip]).map((address) => address + '/32') },
		},
		...(!voice && { room: {
			// Separate streams disable WebRTC lip sync.
			sync_streams: true,
			enabled_codecs: ['audio/opus', 'audio/red', 'video/h264', 'video/rtx'].map((mime) => ({ mime })),
		} }),
	};
	// Keep the key out of process listings. The server reads the file before announcing readiness.
	const directory = mkdtempSync(join(tmpdir(), 'livekit-'));
	const path = join(directory, 'server.yaml');
	writeFileSync(path, JSON.stringify(settings));
	const server = spawn(command, ['--config', path], { stdio: ['ignore', 'ignore', 'pipe'] });
	const started = Promise.withResolvers();
	const logs = [];
	let closing = false;
	const closed = new Promise((resolve) => server.once('close', resolve));
	function close() {
		closing = true;
		if (server.exitCode === null) server.kill('SIGKILL');
		return closed.then(() => rmSync(directory, { recursive: true, force: true }));
	}
	defer?.(close);
	function failed(error) {
		started.reject(error);
		if (!closing) fail(error);
	}
	server.on('error', failed);
	server.on('exit', (code, signal) => failed(Error('livekit-server exited: ' + (code ?? signal))));
	createInterface({ input: server.stderr }).on('line', (line) => {
		process.stderr.write(line + '\n');
		if (!line.startsWith('{')) return;
		try {
			const entry = JSON.parse(line);
			if (voice) logs.push(entry);
			if (entry.msg !== 'starting LiveKit server') return;
			if (typeof entry.version !== 'string' || !entry.version) throw Error('missing LiveKit version');
			started.resolve(entry.version);
		} catch (error) {
			failed(error);
		}
	});
	try {
		return { key, udp: UDP, logs, pid: server.pid, version: await started.promise, close };
	} catch (error) {
		await close();
		throw error;
	}
}
