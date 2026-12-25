// Drive one role's Chromium and watch every transport it opens.
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { createReadStream, createWriteStream, existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pipeline } from "node:stream/promises";
import { setTimeout as sleep } from "node:timers/promises";

const { chromium } = createRequire(`${process.env.BENCH_MOQ_JS_RELAY}/`)("playwright-core");
const config = JSON.parse(readFileSync(0, "utf8"));
const root = `/${randomUUID()}/`;
const failure = Promise.withResolvers();
failure.promise.catch(() => {});

// Tell the other role, or the runner, about this end through the shared control directory.
function signal(name, value = {}) {
	const path = join(config.control_dir, name);
	writeFileSync(`${path}.tmp`, JSON.stringify(value));
	renameSync(`${path}.tmp`, path);
}
// The runner owns every deadline, and stops this process when the other role fails.
async function signaled(name) {
	const path = join(config.control_dir, name);
	while (!existsSync(path)) await sleep(5);
	return JSON.parse(readFileSync(path, "utf8"));
}

const shared = (name) => join(import.meta.dirname, "../chromium", name);
const scripts = {
	"page.js": join(process.env.BENCH_MOQ_JS_RELAY, "page.js"),
	...Object.fromEntries(["media.mjs", "worker.mjs", "audio.mjs"].map((name) => [name, shared(name)])),
};
const inputs = { video: config.input_video, pcm: config.input_pcm };
const server = createServer(async (req, res) => {
	try {
		const path = req.url.startsWith(root) ? req.url.slice(root.length) : undefined;
		if (req.method === "GET") {
			if (path === "") return res.setHeader("Content-Type", "text/html").end("<!doctype html><body></body>");
			if (path === "clock") return res.end(String(Number(process.hrtime.bigint()) / 1e6));
			if (Object.hasOwn(scripts, path)) {
				res.setHeader("Content-Type", "text/javascript");
				return await pipeline(createReadStream(scripts[path]), res);
			}
			if (inputs[path]) return await pipeline(createReadStream(inputs[path]), res);
		} else if (path === "pcm" && config.output_pcm) {
			await pipeline(req, createWriteStream(config.output_pcm));
			return res.end();
		} else if (path === "frame" && config.output_pcm) {
			// The worker awaits each acknowledgement. Frame stdout for the Python writer.
			const length = Buffer.alloc(4);
			length.writeUInt32LE(Number(req.headers["content-length"]));
			process.stdout.write(length);
			for await (const chunk of req) if (!process.stdout.write(chunk)) await once(process.stdout, "drain");
			return res.end();
		}
		res.writeHead(404).end();
	} catch (error) {
		failure.reject(error);
		res.destroy();
	}
});

// The local end of Chromium's QUIC socket, as the kernel lists it in this network namespace.
function local(endpoint) {
	const [host, port] = endpoint.split(":");
	const hex = (number, width) => number.toString(16).toUpperCase().padStart(width, "0");
	const remote = `${host.split(".").reverse().map((byte) => hex(Number(byte), 2)).join("")}:${hex(Number(port), 4)}`;
	const found = [];
	for (const line of readFileSync("/proc/net/udp", "utf8").split("\n").slice(1)) {
		const [, from, to] = line.trim().split(/\s+/);
		if (to !== remote) continue;
		const [ip, bound] = from.split(":");
		found.push(`${ip.match(/../g).reverse().map((byte) => parseInt(byte, 16)).join(".")}:${parseInt(bound, 16)}`);
	}
	if (found.length !== 1) throw Error(`expected one socket to ${endpoint}, got ${found}`);
	return found[0];
}

async function run(browser) {
	// Room for the player's canvas and the video that the shared capture plays, one above the other.
	const context = await browser.newContext({ viewport: { width: 1280, height: 1440 } });
	// The impaired role dials a private address, which Chromium otherwise asks its user about.
	// Without the microphone's permission it also rounds the speaker delay to 8 ms.
	await context.grantPermissions(["local-network-access", "microphone"]);
	const page = await context.newPage();
	page.on("pageerror", failure.reject);
	page.on("crash", () => failure.reject(Error("page crashed")));
	page.on("console", (message) => {
		if (["warning", "error"].includes(message.type())) console.error(config.role, message.text());
	});
	const cdp = await context.newCDPSession(page);
	// Keep raw frames out of DevTools' network events.
	await cdp.send("Network.enable", { maxPostDataSize: 1 });
	const dials = new Map();
	let remote;
	cdp.on("Network.webTransportCreated", ({ transportId, url }) => {
		remote = new URL(url).host;
		if (remote !== config.endpoint) failure.reject(Error(`unexpected transport ${url}`));
		dials.set(transportId, false);
	});
	cdp.on("Network.webTransportConnectionEstablished", ({ transportId }) => dials.set(transportId, true));
	cdp.on("Network.webSocketCreated", ({ url }) => failure.reject(Error(`WebSocket fallback to ${url}`)));
	await page.goto(`http://127.0.0.1:${server.address().port}${root}`);
	await page.addScriptTag({ url: "page.js", type: "module" });
	await page.evaluate((options) => window.connect(options), { endpoint: config.endpoint, pin: config.pin });

	let result, hop;
	// Read before the other end may hang up.
	const observe = () => {
		hop = { local: local(config.endpoint), remote };
	};
	if (config.input_video) {
		await page.exposeFunction("started", (origin_ms) => signal("origin.json", { origin_ms }));
		await page.evaluate((ladder) => window.publish(ladder), config.ladder);
		await signaled("recording");
		await page.evaluate(() => window.play());
		signal("sent");
		// Whatever is still queued leaves while the receiver drains its playout.
		await signaled("received");
		result = await page.evaluate(() => window.published());
		observe();
	} else {
		await page.evaluate(
			(options) => window.watch(options),
			{ minLatencyMs: config.min_latency_ms ?? null, maxLatencyMs: config.max_latency_ms ?? null },
		);
		signal("recording");
		const { origin_ms } = await signaled("origin.json");
		await signaled("sent");
		result = await page.evaluate((origin_ms) => window.watched(origin_ms), origin_ms);
		observe();
		signal("received");
	}
	writeFileSync(config.result, JSON.stringify({ ...result, hop, dials: [...dials.values()], chromium: browser.version() }));
}

server.listen(0, "127.0.0.1");
await once(server, "listening");
const browser = await chromium.launch({
	channel: "chromium",
	args: [
		"--disable-gpu",
		"--disable-background-networking",
		"--disable-field-trial-config",
		"--use-fake-device-for-media-stream",
		"--autoplay-policy=no-user-gesture-required",
	],
});
try {
	await Promise.race([run(browser), failure.promise]);
} finally {
	await browser.close();
	server.close();
}
