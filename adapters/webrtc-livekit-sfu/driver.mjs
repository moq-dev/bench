// Run one role's LiveKit client and exchange its signaling through the control directory.
import { once } from 'node:events';
import { createConnection, createServer } from 'node:net';
import { join } from 'node:path';
import { drive } from '../chromium/driver.mjs';
import { HOST, PORT, mintToken, startLiveKit } from '../chromium/livekit.mjs';

const here = import.meta.dirname;

const describe = ({ role }) => ({
	page: join(here, 'room.js'),
	sdk: join(process.env.BENCH_LIVEKIT_CLIENT, 'dist/livekit-client.umd.js'),
	flags: role === 'peer' ? ['--allow-loopback-in-peer-connection'] : [],
});

await using resources = new AsyncDisposableStack();
await drive(describe, async ({ page, call, config, signal, signaled, fail }) => {
	// The signaling WebSocket crosses between the namespaces on a Unix socket.
	const socket = join(config.control_dir, 'signal.sock');
	const peer = config.role === 'peer';
	const server = peer && await startLiveKit({ ip: config.local_ip, voice: false, fail });
	if (server) resources.defer(server.close);
	const host = HOST + ':' + PORT;
	const proxy = createServer((near) => {
		const far = createConnection(peer ? { host: HOST, port: PORT } : { path: socket });
		near.on('error', () => far.destroy()).pipe(far);
		far.on('error', () => near.destroy()).pipe(near);
	});
	resources.defer(() => proxy.close());
	proxy.listen(peer ? { path: socket } : { host: HOST, port: PORT });
	await once(proxy, 'listening');
	if (peer) {
		signal('session', {
			sender: mintToken(server.key, 'sender', { roomJoin: true, canPublish: true, canSubscribe: false }, 600),
			receiver: mintToken(server.key, 'receiver', { roomJoin: true, canPublish: false, canSubscribe: true }, 600),
		});
	}
	const tokens = await signaled('session');

	await page.exposeFunction('published', async () => {
		// Ask the SFU itself which layers the publisher's track registered.
		if (!peer) return null;
		const response = await fetch(`http://${host}/twirp/livekit.RoomService/ListParticipants`, {
			method: 'POST', body: JSON.stringify({ room: 'bench' }),
			headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + mintToken(server.key, 'admin', { roomAdmin: true }, 600) },
		});
		if (!response.ok) throw Error('RoomService ' + response.status + ' ' + (await response.text()));
		return (await response.json()).participants.flatMap(({ tracks }) => tracks ?? []);
	});
	const result = await call('run', { ...config, url: 'ws://' + host, token: tokens[config.sending ? 'sender' : 'receiver'] });
	// run() returns after disconnect. Keep the SFU up until the impaired client has left.
	if (peer) {
		result.manifest.versions = { livekit: server.version };
		result.manifest.server_pid = server.pid;
		await signaled('left');
	} else {
		signal('left');
	}
	return result;
});
