// Drive the caller's Chromium and place what it reports on the host's clock.
import { readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { calibrate, open, openRoom, publish } from "../chromium/driver.mjs";

const config = JSON.parse(readFileSync(process.argv[2], "utf8"));
// Epoch 4 routes the browser AEC row through the shared PulseAudio room. The old Web Audio
// convolution remains selected for active Epoch 3 runs until the staged epoch is cut over.
const room = config.epoch >= 4 && config.call.echo ? await openRoom(config.room) : null;
let interrupt;
const { page, close, call, dials, version } = await open({
	role: "caller", page: config.page, endpoint: config.endpoint, room,
});
try {
	const { rtt, toHost } = await calibrate(page);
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
	let roomCapture;
	if (room) await page.exposeFunction("stopRoom", async () => {
		roomCapture = await room.command("stop");
		return roomCapture;
	});
	await page.exposeFunction("report", (event, at) => {
		// Arming the room after the caller has been heard makes the agent's reply the far end of the
		// echo test. room.py reports the actual near-end origin after it observes that reply.
		if (event === "recording" && room && !interrupt) {
			interrupt = room.command("interrupt").then((interrupted) => {
				publish(join(config.control, "utterance_started"), {
					event: "utterance_started", monotonic_ms: interrupted.origin,
				});
				return interrupted;
			});
			// Cleanup closes the room while the command may still be pending. Keep that
			// rejection attached so a real page failure remains the reported error.
			interrupt.catch(() => {});
		}
		publish(join(config.control, event), { event, monotonic_ms: toHost(at) });
	});
	const { speaker, ...result } = await call("call", { ...config.call, epoch: config.epoch, room: Boolean(room) });
	if (room) {
		await interrupt;
		if (!roomCapture) throw Error("the Epoch 4 room did not capture its stop boundary");
	} else {
		writeFileSync(config.pcm, Buffer.from(speaker.pcm, "base64"));
	}
	publish(config.result, {
		...result,
		...(roomCapture && { room: roomCapture }),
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
	try {
		await close();
	} finally {
		await room?.close();
	}
}
