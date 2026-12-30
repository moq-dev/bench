// Shared atomic announcements and Unix-socket control helpers for adapters.
import { once } from 'node:events';
import { existsSync, readFileSync, renameSync, writeFileSync, watch } from 'node:fs';
import http from 'node:http';
import { createConnection, createServer } from 'node:net';
import { dirname } from 'node:path';

export function publish(path, value = {}) {
	const partial = `${path}.${process.pid}.tmp`;
	writeFileSync(partial, JSON.stringify(value));
	renameSync(partial, path);
}

export async function published(path, stop) {
	const watcher = watch(dirname(path));
	try {
		while (!existsSync(path)) {
			if (stop && existsSync(stop)) return null;
			await once(watcher, 'change');
		}
	} finally {
		watcher.close();
	}
	return JSON.parse(readFileSync(path, 'utf8'));
}

export async function controlServer(socketPath, routes, resources, onError = (error) => console.error(error)) {
	const server = http.createServer(async (request, response) => {
		try {
			const body = Buffer.concat(await request.toArray()).toString();
			const route = routes[request.url];
			if (!route) throw Error(`unknown control route ${request.url}`);
			response.end(JSON.stringify((await route(body ? JSON.parse(body) : null)) ?? null));
		} catch (error) {
			onError(error);
			response.writeHead(500).end();
		}
	});
	resources?.defer(() => server.close());
	server.listen(socketPath);
	await once(server, 'listening');
	return server;
}

export async function controlPost(socketPath, path, value = null) {
	const request = http.request({ socketPath, path, method: 'POST' });
	request.end(JSON.stringify(value));
	const [response] = await once(request, 'response');
	const body = Buffer.concat(await response.toArray()).toString();
	if (response.statusCode !== 200) throw Error(`${path} failed`);
	return JSON.parse(body);
}

export async function unixProxy({ listen, target, resources }) {
	const proxy = createServer((near) => {
		const far = createConnection(target);
		near.on('error', () => far.destroy()).pipe(far);
		far.on('error', () => near.destroy()).pipe(near);
	});
	resources?.defer(() => proxy.close());
	proxy.listen(listen);
	await once(proxy, 'listening');
	return proxy;
}
