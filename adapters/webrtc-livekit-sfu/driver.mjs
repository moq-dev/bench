// Run one role's LiveKit client and exchange its signaling through the control directory.
import { once } from 'node:events';
import { createConnection, createServer } from 'node:net';
import { join } from 'node:path';
import { drive } from '../chromium/driver.mjs';

const here = import.meta.dirname;

const describe = ({ role }) => ({
	page: join(here, 'room.js'),
	sdk: join(process.env.BENCH_LIVEKIT_CLIENT, 'dist/livekit-client.umd.js'),
	flags: role === 'peer' ? ['--allow-loopback-in-peer-connection'] : [],
});

await drive(describe, async ({ page, call, config, signal, signaled }) => {
	// The signaling WebSocket crosses between the namespaces on a Unix socket.
	const socket = join(config.control_dir, 'signal.sock');
	const peer = config.role === 'peer';
	const { host, hostname, port } = new URL(config.url);
	const proxy = createServer((near) => {
		const far = createConnection(peer ? { host: hostname, port } : { path: socket });
		near.on('error', () => far.destroy()).pipe(far);
		far.on('error', () => near.destroy()).pipe(near);
	});
	proxy.listen(peer ? { path: socket } : { host: hostname, port });
	await once(proxy, 'listening');
	if (peer) signal('session', config.session);
	const { tokens } = await signaled('session');

	await page.exposeFunction('published', async () => {
		// Ask the SFU itself which layers the publisher's track registered.
		if (!peer) return null;
		const response = await fetch(`http://${host}/twirp/livekit.RoomService/ListParticipants`, {
			method: 'POST', body: JSON.stringify({ room: 'bench' }),
			headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + tokens.admin },
		});
		if (!response.ok) throw Error('RoomService ' + response.status + ' ' + (await response.text()));
		return (await response.json()).participants.flatMap(({ tracks }) => tracks ?? []);
	});
	const { session, ...options } = config;
	const result = await call('run', { ...options, token: tokens[config.sending ? 'sender' : 'receiver'] });
	if (peer) result.manifest.versions = { ...session.versions, ...result.manifest.versions };
	proxy.close();
	return result;
});
