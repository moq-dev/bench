// Drive one role's Chromium and watch every transport it opens.
import { createReadStream, createWriteStream, existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { once } from "node:events";
import { spawn } from "node:child_process";
import { join } from "node:path";
import { chromium } from "playwright-core";

const config = JSON.parse(process.argv[2]);
const monotonic = () => Number(process.hrtime.bigint()) / 1e6;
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
	while (!existsSync(path)) await new Promise((resolve) => setTimeout(resolve, 10));
	return JSON.parse(readFileSync(path, "utf8"));
}

const files = { "/page.js": join(import.meta.dirname, "page.js") };
const sinks = {};
let convert;
if (config.input_video) {
	files["/video"] = config.input_video;
	files["/audio"] = config.input_audio;
} else {
	const size = ["-pix_fmt", "rgba", "-s", "1280x720", "-r", "30"];
	const y4m = ["-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", config.output_video];
	convert = spawn("ffmpeg", ["-loglevel", "error", "-f", "rawvideo", ...size, "-i", "-", ...y4m], {
		stdio: ["pipe", "ignore", "inherit"],
	});
	sinks["/paint"] = convert.stdin;
	sinks["/pcm"] = createWriteStream(config.pcm);
	for (const sink of Object.values(sinks)) sink.on("error", failure.reject);
}
const server = createServer(async (req, res) => {
	if (req.headers.host !== new URL(url).host || (req.method === "POST" && req.headers.origin !== url))
		return res.writeHead(403).end();
	if (req.url === "/") return res.end("<!doctype html><body></body>");
	if (req.url === "/page.js") res.setHeader("Content-Type", "text/javascript");
	if (Object.hasOwn(files, req.url)) return createReadStream(files[req.url]).pipe(res);
	if (req.method !== "POST" || !Object.hasOwn(sinks, req.url)) return res.writeHead(404).end();
	const sink = sinks[req.url];
	try {
		for await (const chunk of req) if (!sink.write(chunk)) await once(sink, "drain");
		res.end();
	} catch (error) {
		failure.reject(error);
		res.destroy();
	}
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const url = `http://127.0.0.1:${server.address().port}`;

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
	const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
	// The impaired role dials a private address, which Chromium otherwise asks its user about.
	await context.grantPermissions(["local-network-access"]);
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
	await page.goto(url);
	await page.addScriptTag({ url: "/page.js", type: "module" });

	// Chromium's performance clock and CLOCK_MONOTONIC tick together. Keep the tightest reading.
	let clock;
	for (let i = 0; i < 30; i++) {
		const before = monotonic();
		const now = await page.evaluate(() => performance.now());
		const rtt = monotonic() - before;
		if (!clock || rtt < clock.rtt) clock = { rtt, offset: before + rtt / 2 - now };
	}
	if (clock.rtt > 10) throw Error(`cannot place the page on the host clock: ${clock.rtt} ms round trip`);
	const host = (ms) => ms + clock.offset;

	await page.evaluate((options) => window.connect(options), { endpoint: config.endpoint, pin: config.pin });
	let result;
	if (config.input_video) {
		await page.exposeFunction("started", (at) => signal("origin.json", { origin_ms: host(at) }));
		await page.evaluate(() => window.publish());
		await signaled("recording");
		signal("sent", { duration_ms: await page.evaluate(() => window.play()) });
		// Whatever is still queued leaves while the receiver drains its playout.
		await signaled("received");
		result = await page.evaluate(() => window.published());
	} else {
		await page.evaluate(() => window.watch());
		signal("recording");
		const { origin_ms } = await signaled("origin.json");
		const { duration_ms } = await signaled("sent");
		result = await page.evaluate(() => window.watched());
		result.video = result.video.map(({ at, ...size }) => ({ capture_ms: host(at), ...size }));
		result.marks = result.marks.map(({ sample, at }) => ({ sample, capture_ms: host(at) }));
		// The player also runs dry once the clip is over, which is no gap.
		result.gaps = result.gaps
			.map(({ at, ms }) => ({ at_ms: host(at) - origin_ms, ms }))
			.filter(({ at_ms }) => at_ms >= 0 && at_ms < duration_ms);
		result.origin_ms = origin_ms;
		for (const sink of Object.values(sinks)) sink.end();
		const [[code]] = await Promise.all([once(convert, "close"), once(sinks["/pcm"], "close")]);
		if (code !== 0) throw Error("video conversion failed");
		signal("received");
	}
	const hop = { local: local(config.endpoint), remote };
	const report = { ...result, hop, dials: [...dials.values()], chromium: browser.version(), clock_error_ms: clock.rtt / 2 };
	writeFileSync(config.result, JSON.stringify(report));
}

const browser = await chromium.launch({
	channel: "chromium",
	args: [
		// The publisher's allocator needs QUIC send estimates, as in MoQ's own browser benchmark.
		"--enable-blink-features=WebTransportStats",
		"--disable-gpu",
		"--autoplay-policy=no-user-gesture-required",
	],
});
try {
	await Promise.race([run(browser), failure.promise]);
} finally {
	convert?.stdin.destroy();
	server.close();
	await browser.close();
}
