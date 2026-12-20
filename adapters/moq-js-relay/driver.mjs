import { createReadStream, createWriteStream, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { once } from "node:events";
import { spawn } from "node:child_process";

const { chromium } = createRequire(process.cwd() + "/package.json")("playwright");
const config = JSON.parse(process.argv[2]);
const files = { "/page": "dist/pin/media.js", "/video": config.input_video, "/audio": config.input_audio };
let convert, audio;
const server = createServer(async (req, res) => {
	if (
		req.headers.host !== server.address().address + ":" + server.address().port ||
		(req.method === "POST" && req.headers.origin !== url)
	)
		return res.writeHead(403).end();
	if (req.url === "/page") res.setHeader("Content-Type", "text/javascript");
	if (req.url === "/favicon.ico") return res.writeHead(204).end();
	if (req.url === "/") return res.end("<!doctype html><body></body>");
	if (Object.hasOwn(files, req.url)) return createReadStream(files[req.url]).pipe(res);
	const dest = req.url === "/paint" ? convert.stdin : req.url === "/pcm" ? audio : null;
	if (!dest || req.method !== "POST") return res.writeHead(404).end();
	try {
		for await (const chunk of req) {
			if (!dest.write(chunk)) await once(dest, "drain");
		}
		res.end();
	} catch (error) {
		failure.reject(error);
		res.destroy();
	}
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const url = "http://127.0.0.1:" + server.address().port;
const browsers = [];
const failure = Promise.withResolvers();

async function peer(role) {
	const browser = await chromium.launch({
		channel: "chromium",
		args: [
			"--enable-blink-features=WebTransportStats",
			"--disable-gpu",
			"--autoplay-policy=no-user-gesture-required",
		],
	});
	browsers.push(browser);
	const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
	page.on("pageerror", failure.reject);
	page.on("console", (msg) => {
		if (["warning", "error"].includes(msg.type())) console.error(role, msg.text());
	});
	const cdp = await page.context().newCDPSession(page);
	await cdp.send("Network.enable", { maxPostDataSize: 1 });
	const expected = config.mode === role ? config.shaped : config.target;
	let id, remote;
	cdp.on("Network.webTransportCreated", (event) => {
		if (id || new URL(event.url).host !== expected) failure.reject(Error("unexpected transport " + event.url));
		id = event.transportId;
		remote = new URL(event.url).host;
	});
	cdp.on("Network.webSocketCreated", () => failure.reject(Error("WebSocket fallback")));
	const ready = Promise.withResolvers();
	cdp.on("Network.webTransportConnectionEstablished", (event) => {
		if (event.transportId !== id) failure.reject(Error("unobserved WebTransport"));
		ready.resolve();
	});
	await page.goto(url);
	await page.addScriptTag({ url: url + "/page", type: "module" });
	await page.evaluate((opts) => window.setup(opts), { role, expected, pin: config.pin });
	await ready.promise;
	return { page, remote, version: browser.version() };
}

async function run() {
	const [sender, receiver] = await Promise.all([peer("sender"), peer("receiver")]);
	if (sender.version !== receiver.version) throw Error("mixed browser versions");
	convert = spawn(
		"ffmpeg",
		[
			"-loglevel",
			"error",
			"-f",
			"rawvideo",
			"-pix_fmt",
			"rgba",
			"-s",
			"1280x720",
			"-r",
			"30",
			"-i",
			"-",
			"-pix_fmt",
			"yuv420p",
			"-f",
			"yuv4mpegpipe",
			config.output_video,
		],
		{ stdio: ["pipe", "ignore", "inherit"] },
	);
	const exit = once(convert, "close");
	audio = createWriteStream("audio.raw");
	for (const stream of [convert.stdin, audio]) stream.on("error", failure.reject);
	await receiver.page.waitForFunction(() => window.recording);
	const origin_ms = await sender.page.evaluate((options) => window.play(options), {
		samples: config.samples,
		header: config.header,
	});
	const {
		video_ms,
		audio: log,
		...rx
	} = await receiver.page.evaluate((origin) => window.finish(origin), origin_ms);
	const tx = await sender.page.evaluate(() => window.report());
	await Promise.all([sender, receiver].map(({ page }) => page.evaluate(() => window.disconnect())));
	if (!tx.estimates.length) throw Error("no WebTransport sender rate samples");
	convert.stdin.end();
	audio.end();
	await once(audio, "close");
	if ((await exit)[0] !== 0) throw Error("video conversion failed");
	if (tx.transport !== "webtransport" || rx.transport !== tx.transport) throw Error("wrong transport");
	writeFileSync(config.timestamps_out, JSON.stringify({ origin_ms, video_ms, audio: log }));
	writeFileSync(
		"result.json",
		JSON.stringify({
			adapter: "moq-js-relay",
			topology: "relay",
			mode: config.mode,
			...tx,
			...rx,
			hop: { remote: (config.mode === "sender" ? sender : receiver).remote },
			versions: { chromium: sender.version },
		}),
	);
}

try {
	await Promise.race([run(), failure.promise]);
} finally {
	convert?.stdin.end();
	audio?.end();
	server.close();
	await Promise.all(browsers.map((b) => b.close()));
}
