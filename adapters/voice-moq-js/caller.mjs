// Drive the caller's Chromium and place what it reports on the host's clock.
import { readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { calibrate, open, publish } from "../chromium/driver.mjs";

const config = JSON.parse(readFileSync(process.argv[2], "utf8"));
const { page, close, call, dials, version } = await open({ role: "caller", page: config.page, endpoint: config.endpoint });
try {
	const { rtt, toHost } = await calibrate(page);
	await page.exposeFunction("report", (event, at) =>
		publish(join(config.control, event), { event, monotonic_ms: toHost(at) }),
	);
	// Settle that nobody answers, unless the agent already does. It settles the same link.
	await page.exposeFunction("giveUp", () => {
		try {
			symlinkSync("abort", join(config.control, "turn"));
			return true;
		} catch (error) {
			if (error.code === "EEXIST") return false;
			throw error;
		}
	});
	const { speaker, ...result } = await call("call", config.call);
	writeFileSync(config.pcm, Buffer.from(speaker.pcm, "base64"));
	publish(config.result, {
		...result,
		origin: toHost(result.origin),
		dialed: toHost(result.dialed),
		sessions: result.sessions.map(toHost),
		interrupted: result.interrupted === undefined ? null : toHost(result.interrupted),
		speaker: { marks: speaker.marks.map(({ sample, at }) => ({ sample, at: toHost(at) })), rate: speaker.rate },
		clock_error_ms: rtt / 2,
		remote: dials.remote,
		dials: dials.established(),
		chromium: version,
	});
} finally {
	await close();
}
