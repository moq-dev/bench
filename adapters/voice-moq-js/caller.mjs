// Drive the caller's Chromium and watch every transport it opens.
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright-core";

const config = JSON.parse(readFileSync(process.argv[2], "utf8"));
const monotonic = () => Number(process.hrtime.bigint()) / 1e6;
const failure = Promise.withResolvers();
failure.promise.catch(() => {});

function write(path, value) {
	writeFileSync(`${path}.tmp`, JSON.stringify(value));
	renameSync(`${path}.tmp`, path);
}

const browser = await chromium.launch({
	channel: "chromium",
	args: [
		"--disable-gpu",
		"--autoplay-policy=no-user-gesture-required",
		"--disable-background-networking",
		"--disable-field-trial-config",
	],
});
try {
	const context = await browser.newContext();
	// The caller dials a private address, which Chromium otherwise asks its user about. A caller also
	// lets the page use its microphone, and Chromium then reports outputLatency to 3 ms instead of 8.
	await context.grantPermissions(["local-network-access", "microphone"]);
	const page = await context.newPage();
	page.on("pageerror", failure.reject);
	page.on("crash", () => failure.reject(Error("page crashed")));
	page.on("console", (message) => {
		if (["warning", "error"].includes(message.type())) console.error("caller", Math.round(monotonic()), message.text());
	});
	// Localhost is a secure context. Nothing listens there: every request is answered here.
	await page.route("**/*", (route) => {
		const path = new URL(route.request().url()).pathname;
		if (path === "/") return route.fulfill({ contentType: "text/html", body: "<!doctype html><body></body>" });
		if (path === "/page.js") return route.fulfill({ contentType: "text/javascript", body: readFileSync(config.page) });
		return route.fulfill({ status: 404 });
	});
	const cdp = await context.newCDPSession(page);
	await cdp.send("Network.enable");
	const dials = new Map();
	let remote;
	cdp.on("Network.webTransportCreated", ({ transportId, url }) => {
		if (new URL(url).host !== config.endpoint) failure.reject(Error(`unexpected transport ${url}`));
		dials.set(transportId, false);
		remote = new URL(url).host;
	});
	cdp.on("Network.webTransportConnectionEstablished", ({ transportId }) => dials.set(transportId, true));
	cdp.on("Network.webSocketCreated", ({ url }) => failure.reject(Error(`WebSocket fallback to ${url}`)));

	await page.goto("http://localhost/");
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
	await page.exposeFunction("report", (event, at) =>
		write(join(config.control, event), { event, monotonic_ms: host(at) }),
	);
	const result = await Promise.race([page.evaluate((options) => window.call(options), config.call), failure.promise]);
	const { speaker, ...rest } = result;
	writeFileSync(config.pcm, Buffer.from(speaker.pcm, "base64"));
	writeFileSync(
		config.result,
		JSON.stringify({
			...rest,
			origin: host(result.origin),
			dialed: host(result.dialed),
			sessions: result.sessions.map(host),
			speaker: { marks: speaker.marks.map(({ sample, at }) => ({ sample, at: host(at) })), rate: speaker.rate },
			clock_error_ms: clock.rtt / 2,
			remote,
			dials: [...dials.values()],
			chromium: browser.version(),
		}),
	);
} finally {
	await browser.close();
}
