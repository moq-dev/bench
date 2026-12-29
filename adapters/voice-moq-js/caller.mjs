// Drive the caller's Chromium and place what it reports on the host's clock.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { calibrate, open, publish } from "../chromium/driver.mjs";

const config = JSON.parse(readFileSync(process.argv[2], "utf8"));
const { page, close, call, dials, version } = await open({ role: "caller", page: config.page, endpoint: config.endpoint });
try {
	const { rtt, toHost } = await calibrate(page);
	await page.exposeFunction("report", (event, at) =>
		publish(join(config.control, event), { event, monotonic_ms: toHost(at) }),
	);
	const abort = setInterval(() => {
		if (existsSync(join(config.control, "abort"))) page.evaluate(() => globalThis.abort?.());
	}, 20);
	let value;
	try {
		value = await call("call", config.call);
	} finally {
		clearInterval(abort);
	}
	const { speaker, ...result } = value;
	writeFileSync(config.pcm, Buffer.from(speaker.pcm, "base64"));
	publish(config.result, {
		...result,
		origin: toHost(result.origin),
		dialed: toHost(result.dialed),
		sessions: result.sessions.map(toHost),
		rebindDetected: result.rebindDetected === undefined ? undefined : toHost(result.rebindDetected),
		speaker: { marks: speaker.marks.map(({ sample, at }) => ({ sample, at: toHost(at) })), rate: speaker.rate },
		clock_error_ms: rtt / 2,
		remote: dials.remote,
		dials: dials.established(),
		chromium: version,
	});
} finally {
	await close();
}
