// Drive one role's page, and tie its WebTransport session to a socket in this network namespace.
import { join } from "node:path";
import { drive, localHop } from "../chromium/driver.mjs";

const describe = ({ endpoint }) => ({
	page: join(process.env.BENCH_MOQ_JS_RELAY, "page.js"),
	endpoint,
	// Room for the player's canvas and the video that the shared capture plays, one above the other.
	viewport: { width: 1280, height: 1440 },
});

await drive(describe, async ({ page, call, dials, config, signal, signaled }) => {
	await call("connect", { endpoint: config.endpoint, pin: config.pin });
	// Read before the other end may hang up.
	const observe = () => ({ hop: { local: localHop(config.endpoint), remote: dials.remote }, dials: dials.established() });
	if (config.sending) {
		await page.exposeFunction("started", (origin_ms) => signal("origin.json", { origin_ms }));
		await call("publish", config.ladder);
		await signaled("recording");
		await call("play");
		signal("sent");
		// Whatever is still queued leaves while the receiver drains its playout.
		await signaled("received");
		return { ...(await call("published")), ...observe() };
	}
	await call("watch", { minLatencyMs: config.min_latency_ms, maxLatencyMs: config.max_latency_ms });
	signal("recording");
	const { origin_ms } = await signaled("origin.json");
	await signaled("sent");
	const result = { ...(await call("watched", origin_ms)), ...observe() };
	// In relay sender mode the peer checks the exporters before releasing the publisher.
	if (!config.ladder || config.mode !== "sender") signal("received");
	return result;
});
