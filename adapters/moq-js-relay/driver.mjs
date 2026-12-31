// Record the WebTransport target and every dial through DevTools.
import { join } from "node:path";
import { drive } from "../chromium/driver.mjs";

const describe = ({ endpoint }) => ({
	page: join(import.meta.dirname, "../../.tmp/moq-js-relay/page.js"),
	endpoint,
});

await drive(describe, async ({ page, call, dials, config, signal, signaled }) => {
	await call("connect", { endpoint: config.endpoint, pin: config.pin, transport: config.transport });
	if (config.sending) {
		await page.exposeFunction("started", (origin_ms) => signal("origin.json", { origin_ms }));
		await call("publish", config.ladder);
		await signaled("recording");
		await call("play");
		signal("sent");
		// Whatever is still queued leaves while the receiver drains its playout.
		await signaled("received");
		return { ...(await call("published")), hop: { remote: dials.remote }, dials: dials.established() };
	}
	await call("watch", { minLatencyMs: config.min_latency_ms, maxLatencyMs: config.max_latency_ms });
	signal("recording");
	const { origin_ms } = await signaled("origin.json");
	await signaled("sent");
	const result = { ...(await call("watched", origin_ms)), hop: { remote: dials.remote }, dials: dials.established() };
	// In relay sender mode the peer checks the exporters before releasing the publisher.
	if (!config.ladder || config.mode !== "sender") signal("received");
	return result;
});
