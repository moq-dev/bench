// The MoQ JS rows adapt to Chromium's own send-rate estimate, which a browser pin can silently lose.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { createInterface } from "node:readline";
import test from "node:test";

const { chromium } = createRequire(`${process.env.BENCH_VOICE_MOQ_JS}/`)("playwright-core");

/** Start a relay on loopback and return where to dial it and which certificate to pin. */
async function serve(t) {
	const relay = spawn(
		"moq-relay",
		["--listen", "127.0.0.1:0", "--auth-public", "", "--listen-tls-generate", "127.0.0.1", "--web-http-listen", "127.0.0.1:0"],
		{ stdio: ["ignore", "ignore", "pipe"], env: { ...process.env, NO_COLOR: "1" } },
	);
	t.after(() => relay.kill());
	const ports = {};
	for await (const line of createInterface({ input: relay.stderr })) {
		const [, address, kind] = line.match(/listening addr=([\d.]+:\d+) kind="(http|quic)"/) ?? [];
		if (kind) ports[kind] = address;
		if (ports.http && ports.quic) break;
	}
	relay.stderr.resume();
	const pin = await (await fetch(`http://${ports.http}/certificate.sha256`)).text();
	return { origin: `http://${ports.http}/`, url: `https://${ports.quic}/`, pin: pin.trim() };
}

test("stock Chromium estimates a live WebTransport session's send rate", { timeout: 60_000 }, async (t) => {
	const { origin, url, pin } = await serve(t);
	const browser = await chromium.launch({ channel: "chromium" });
	t.after(() => browser.close());
	const context = await browser.newContext();
	await context.grantPermissions(["local-network-access"]);
	const page = await context.newPage();
	await page.goto(`${origin}certificate.sha256`);
	assert.equal(await page.evaluate(() => typeof WebTransport.prototype.getStats), "function");
	const stats = await page.evaluate(
		async ({ url, pin }) => {
			const session = new WebTransport(url, {
				serverCertificateHashes: [{ algorithm: "sha-256", value: Uint8Array.fromHex(pin) }],
			});
			await session.ready;
			const { estimatedSendRate, smoothedRtt } = await session.getStats();
			session.close();
			return { estimatedSendRate, smoothedRtt };
		},
		{ url, pin },
	);
	t.diagnostic(`${browser.version()} ${JSON.stringify(stats)}`);
	assert.ok(stats.estimatedSendRate > 0, JSON.stringify(stats));
});
