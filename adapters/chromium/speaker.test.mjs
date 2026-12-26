import assert from "node:assert/strict";
import test from "node:test";
import { SpeakerClock } from "./speaker.mjs";

const TICK = 10;
const RATE = 48;

/**
 * Play through Chromium's output path. The device asks for 10 ms every 10 ms, skips `skips` ms at
 * the ticks it names, and the audio thread sleeps through `stalls`. It then needs `work` ms per
 * missed callback, and stamps each with the newest device time.
 */
function play({ skips = {}, stalls = {}, work = 6, ticks = 400 }) {
	const device = [];
	for (let n = 0, skipped = 0; n < ticks; n++) device.push(n * TICK + (skipped += skips[n] ?? 0));
	const clock = new SpeakerClock();
	let done = 0;
	let start = 0;
	let samples = 0;
	for (let n = 0; n < ticks; n++) {
		done = Math.max(device[n], done + work) + (stalls[n] ?? 0);
		const newest = device.findLast((at) => at <= done);
		clock.read({ performanceTime: 1000 + newest, contextTime: (n * TICK) / 1000 }, (n * TICK) / 1000, samples);
		if (!clock.running) start = n + 1;
		else samples += TICK * RATE;
	}
	// Each mark as the tick it starts at, and how far behind the context's clock the speaker is there.
	return { clock, shifts: clock.marks.map(({ sample, at }) => [start + sample / RATE / TICK, at - 1000 - start * TICK - sample / RATE]) };
}

test("a steady speaker needs one mark", () => {
	assert.deepEqual(play({}).shifts, [[1, 0]]);
});

test("callback quantization through one Opus frame leaves the speaker in place", () => {
	const { clock, shifts } = play({ stalls: { 25: 10, 100: 15, 200: 20 } });
	assert.deepEqual(shifts, [[1, 0]]);
	assert.equal(clock.withdrawn_ms, 0);
});

test("only confirmed shifts beyond one Opus frame move the speaker", () => {
	assert.deepEqual(play({ skips: { 100: 20 } }).shifts, [[1, 0]]);
	assert.deepEqual(play({ skips: { 100: 21 } }).shifts, [[1, 0], [100, 21]]);
});

test("a confirmed slip between 20 and 50 ms is withdrawn when the audio thread catches up", () => {
	const { clock } = play({ stalls: { 100: 40 } });
	assert.ok(clock.withdrawn_ms > 20);
});

test("audio the device skipped delays the rest for good", () => {
	const { clock, shifts } = play({ skips: { 100: 80, 250: 120 } });
	assert.deepEqual(shifts, [[1, 0], [100, 80], [250, 200]]);
	assert.equal(clock.withdrawn_ms, 0);
});

test("a stalled audio thread moves nothing once it catches up", () => {
	const { clock, shifts } = play({ stalls: { 100: 130 } });
	assert.ok(clock.withdrawn_ms > 50, `${clock.withdrawn_ms}`);
	for (const [, shift] of shifts) assert.ok(shift <= 20, JSON.stringify(shifts));
});

test("no two samples ever share a time", () => {
	let seed = 1;
	const random = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
	for (let run = 0; run < 300; run++) {
		const pick = (count, limit) => Object.fromEntries(Array.from({ length: count }, () => [Math.floor(random() * 380), random() * limit]));
		const { shifts } = play({ skips: pick(5, 200), stalls: pick(8, 250), work: 1 + random() * 8 });
		for (let i = 1; i < shifts.length; i++) {
			assert.ok(shifts[i][0] > shifts[i - 1][0] && shifts[i][1] >= shifts[i - 1][1], JSON.stringify(shifts));
		}
	}
});
