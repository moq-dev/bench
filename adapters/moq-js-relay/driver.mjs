// Drive one role's page, and tie its WebTransport session to a socket in this network namespace.
import { join } from "node:path";
import { drive, localHop } from "../chromium/driver.mjs";

const describe = ({ endpoint }) => ({
	page: join(import.meta.dirname, "../../.tmp/moq-js-relay/page.js"),
	endpoint,
	// Room for the player's canvas and the video that the shared capture plays, one above the other.
	viewport: { width: 1280, height: 1440 },
});

await drive(describe, async ({ page, call, dials, config, signal, signaled }) => {
	await call("connect", { endpoint: config.endpoint, pin: config.pin });
	// Match the socket against live sessions while both pages are still connected.
	// A hedged dial can leave another socket to the same server in /proc/net/udp.
	const observe = async () => {
		if (config.metrics) {
			const response = await fetch(`http://${config.metrics}/sessions`);
			if (!response.ok) throw Error("relay sessions: " + response.status);
			const { sessions } = await response.json();
			signal("sessions.json", sessions.filter((s) => !s.closed).map((s) => s.remote));
		}
		const accepted = config.ladder ? await signaled("sessions.json") : [(await signaled("accepted.json")).remote];
		return { local: localHop(config.endpoint, accepted), remote: dials.remote };
	};
	if (config.sending) {
		await page.exposeFunction("started", (origin_ms) => signal("origin.json", { origin_ms }));
		await call("publish", config.ladder);
		await signaled("recording");
		await call("play");
		signal("sent");
		const hop = await observe();
		// Whatever is still queued leaves while the receiver drains its playout.
		await signaled("received");
		return { ...(await call("published")), hop, dials: dials.established() };
	}
	await call("watch", { minLatencyMs: config.min_latency_ms, maxLatencyMs: config.max_latency_ms });
	signal("recording");
	const { origin_ms } = await signaled("origin.json");
	await signaled("sent");
	const result = { ...(await call("watched", origin_ms)), hop: await observe(), dials: dials.established() };
	// In relay sender mode the peer checks the exporters before releasing the publisher.
	if (!config.ladder || config.mode !== "sender") signal("received");
	return result;
});
