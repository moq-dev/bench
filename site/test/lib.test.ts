import { expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { comparison, intervals, select } from "@/lib/compare";
import type { Metric } from "@/lib/data";
import { alone } from "@/lib/evidence";
import { cards, extras } from "@/lib/method";
import { face, laps, MARK, ribbon, tally, thickness, voice } from "@/lib/pen";
import { beside, between, format, readout, type Value } from "@/lib/readout";
import { command, hashes } from "@/lib/reproduce";
import { companions, judge, severity, shortfalls, type Tone } from "@/lib/severity";
import { begin, finish, holds, parse, seconds, sizes, wire } from "@/lib/timeline";
import { observations } from "@/lib/tradeoff";
import { history, lanes, type Point, segments, strokes, versionTransitions } from "@/lib/trend";
import { stretches } from "@/lib/video";
import {
	bunch,
	copies,
	facts,
	nick,
	PROTOCOLS,
	protocol,
	rows,
	tables as scenarioTables,
	short,
	TABLES,
	tablesFor,
} from "@/lib/views";
import { loudness, outage as voiceOutage, wav } from "@/lib/voice/chart";
import { keep } from "@/scripts/load";
import { run, runs, site, voices } from "./fixture";

const percent = { unit: "%", better: "higher" } as Metric;

test("formats without hiding a shortfall or a trace", () => {
	expect(format(99.97, percent)).toBe("99.9%");
	expect(format(100, percent)).toBe("100%");
	expect(format(0.02, percent)).toBe("<0.1%");
	expect(format(0, percent)).toBe("0%");
	expect(format(1234, { unit: "ms", better: "lower" })).toBe("1.23\u00a0s");
	expect(format(-12.4, { unit: "ms", better: "zero" })).toBe("\u221212\u00a0ms");
	expect(format(12.4, { unit: "ms", better: "zero" })).toBe("+12\u00a0ms");
	expect(between(850, 1230, { unit: "ms", better: "lower" })).toBe("850\u00a0ms to 1.23\u00a0s");
	expect(between(1050, 1230, { unit: "ms", better: "lower" })).toBe("1.05 to 1.23\u00a0s");
	expect(format(-23, run.metrics["audio.loudness_lufs"])).toBe("−23.0\u00a0LUFS");
	expect(format(0.08, run.metrics["audio.true_peak_dbtp"])).toBe("+0.1\u00a0dBTP");
	expect(format(-0.01, run.metrics["audio.true_peak_dbtp"])).toBe("0.0\u00a0dBTP");
	expect(between(-5.26, 0.23, run.metrics["audio.true_peak_dbtp"])).toBe("−5.3 to +0.2\u00a0dBTP");
	const bits: Metric = { ...percent, unit: "bps", better: "none" };
	expect([0, 64_400, 999_400, 2_345_000, 12_340_000].map((value) => format(value, bits))).toEqual([
		"0\u00a0kbps",
		"64\u00a0kbps",
		"999\u00a0kbps",
		"2.3\u00a0Mbps",
		"12.3\u00a0Mbps",
	]);
	expect(between(850_000, 1_230_000, bits)).toBe("850\u00a0kbps to 1.2\u00a0Mbps");
	expect(between(1_120_000, 1_230_000, bits)).toBe("1.1 to 1.2\u00a0Mbps");
	expect(format(2, { unit: "", better: "lower" })).toBe("2");
	const cpu = run.metrics["resources.server.cpu_per_s"];
	expect(format(0.001, cpu)).toBe("<0.01\u00a0cores");
	expect(format(1, cpu)).toBe("1.00\u00a0core");
	expect(format(1.25, cpu)).toBe("1.25\u00a0cores");
	expect(format(128, run.metrics["resources.sender.peak_rss_mb"])).toBe("128\u00a0MB");
	const gaps = { ...({} as Value), short: "gaps" };
	expect(["0", "1", "2"].map((count) => beside(gaps, count))).toEqual(["0 gaps", "1 gap", "2 gaps"]);
});

test("VMAF and ViSQOL always come with what they do not cover, and VMAF with what it cost", () => {
	const pairs = ["video.frames_received_pct", "video.freeze_pct", "link.bitrate_bps", "link.offered_bitrate_bps"];
	for (const [name, cell] of Object.entries(run.cells)) {
		if (cell.status !== "ok") continue;
		for (const key of ["video.vmaf.mean", "video.vmaf.p05"]) {
			expect([name, ...readout(run, cell, key).paired.map((value) => value.key)]).toEqual([name, ...pairs]);
			expect(lanes(run.metrics, key)).toEqual([key, ...pairs]);
		}
		expect(readout(run, cell, "audio.visqol_mos").paired.map((value) => value.key)).toEqual([
			"audio.audio_coverage_pct",
			"audio.silence_pct",
		]);
	}
	expect(lanes(run.metrics, "audio.visqol_mos")).toEqual([
		"audio.visqol_mos",
		"audio.audio_coverage_pct",
		"audio.silence_pct",
	]);
});

test("a seed that measured nothing never becomes a number", () => {
	const cell = Object.values(run.cells).find(
		(found) => found.status === "ok" && found.summary["video.vmaf.mean"] === null,
	);
	if (cell?.status !== "ok") throw new Error("the synthetic run lost its dead cell");
	expect(readout(run, cell, "video.vmaf.mean")).toMatchObject({
		text: "none",
		range: "",
		iqr: "",
		seeds: ["none", "none", "none"],
		spread: null,
	});
	expect(readout(run, cell, "video.cadence_jitter_ms").text).toBe("too few frames");
	expect(readout(run, cell, "av_sync.lip_sync_ms.abs_p95").text).toBe("no pairs");
	expect(readout(run, cell, "video.unreadable_frames").text).toBe("0");
	const late = structuredClone(cell);
	late.summary["startup.time_to_720p_ms"] = null;
	late.seeds["1"].metrics["startup.time_to_720p_ms"] = null;
	late.seeds["2"].metrics["startup.time_to_720p_ms"] = 9000;
	late.seeds["3"].metrics["startup.time_to_720p_ms"] = null;
	expect(readout(run, late, "startup.time_to_720p_ms").text).toBe("2 of 3 never");
});

test("shows signed lip sync tails and an unsigned magnitude", () => {
	expect(format(-82, run.metrics["av_sync.lip_sync_ms.p05"])).toBe("−82\u00a0ms");
	expect(format(82, run.metrics["av_sync.lip_sync_ms.abs_p95"])).toBe("82\u00a0ms");
});

test("every metric is in a table", () => {
	expect(TABLES.flatMap((table) => table.keys).sort()).toEqual(Object.keys(run.metrics).sort());
});

test("scenario and cell tables use the run's embedded A/V layout", () => {
	const key = "video.staged_probe_ms";
	const found = structuredClone(run);
	found.metrics[key] = { label: "Staged probe", unit: "ms", better: "none", about: "test-only staged metric" };
	const scenario = Object.values(found.scenarios)[0];
	scenario.metrics.push(key);
	found.tables = found.tables?.map((table) =>
		table.label === "Video" ? { ...table, keys: [...table.keys, key] } : table,
	);
	expect(tablesFor(found).flatMap((table) => table.keys)).toContain(key);
	expect(scenarioTables(scenario, found.tables).flatMap((table) => table.keys)).toContain(key);
});

test("a client that sends several sizes says how many, and which one was watched", () => {
	const cell = structuredClone(Object.values(run.cells).find((found) => found.status === "ok"));
	if (cell?.status !== "ok") throw new Error("the synthetic run measured nothing");
	const seeds = Object.values(cell.seeds);
	const layer = { name: "f", width: 1280, height: 720, bytes_sent: 1 };
	for (const seed of seeds) {
		seed.layers = [1, 1, 1].map((frames_sent) => ({ ...layer, frames_sent }));
		seed.resolutions = { "1280x720": 400, "640x360": 100 };
	}
	expect(copies(cell, "sender")).toEqual(["3 sizes sent", "720p watched"]);
	// The server sends its viewer one size, and a direct call has no other.
	expect(copies(cell, "receiver")).toEqual([]);
	// A slow link keeps the top size at home, and the frames of all seeds decide what was watched.
	seeds[0].layers = [1, 1, 0].map((frames_sent) => ({ ...layer, frames_sent }));
	seeds[0].resolutions = { "640x360": 1500 };
	expect(copies(cell, "sender")).toEqual(["2 to 3 sizes sent", "360p watched"]);
	for (const seed of seeds) {
		seed.layers = [{ ...layer, frames_sent: 9 }];
		seed.resolutions = {};
	}
	expect(copies(cell, "sender")).toEqual(["1 size sent"]);
	for (const seed of seeds) seed.layers = null;
	expect(copies(cell, "sender")).toEqual([]);
});

test("rows are grouped by protocol, then path shape, and alphabetical within", () => {
	expect(protocol({ transport: "websocket-tcp" })).toBe("websocket");
	expect(protocol({ transport: "hls-tcp" })).toBe("hls");
	expect(protocol({ transport: "ll-hls-tcp" })).toBe("hls");
	const groups = rows(run);
	const order = Object.keys(PROTOCOLS);
	const rank = groups.map(({ protocol, served }) => 2 * order.indexOf(protocol) + Number(served));
	expect(rank).toEqual([...rank].sort((a, b) => a - b));
	for (const group of groups) {
		// A stack keeps a name of its own once its protocol and path are said.
		const names = group.adapters.map(short);
		expect(names.every(Boolean)).toBe(true);
		expect(new Set(names).size).toBe(names.length);
		for (const adapter of group.adapters) expect(protocol(adapter)).toBe(group.protocol);
	}
	// Beside its protocol alone, a name must still say whether a server sits between.
	for (const all of [run, voices[0]]) {
		const names = rows(all).flatMap(({ protocol, adapters }) => adapters.map((each) => `${protocol} ${nick(each)}`));
		expect(names.every((name) => !name.endsWith(" "))).toBe(true);
		expect(new Set(names).size).toBe(Object.keys(all.adapters).length);
	}
	expect(() => protocol({ transport: "carrier-pigeon" })).toThrow("no protocol is known");
	expect(groups.flatMap((group) => group.adapters)).toHaveLength(Object.keys(run.adapters).length);
	for (const { adapters } of groups) {
		const labels = adapters.map((adapter) => adapter.label);
		expect(labels).toEqual([...labels].sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" })));
	}
});

test("neighbors of a kind are put together, in order", () => {
	expect(bunch(["a1", "a2", "b1", "a3"], ([kind]) => kind)).toEqual([
		{ label: "a", items: ["a1", "a2"] },
		{ label: "b", items: ["b1"] },
		{ label: "a", items: ["a3"] },
	]);
	expect(bunch([], String)).toEqual([]);
});

test("a stack that carries MoQ over something else still says so", () => {
	expect(nick({ label: "MoQ JS QMux WebSocket", transport: "websocket-tcp" })).toBe("MoQ JS QMux");
	expect(nick({ label: "MoQ JS Relay", transport: "webtransport" })).toBe("JS relay");
	expect(nick({ label: "LiveKit SFU", transport: "webrtc-udp" })).toBe("LiveKit");
});

test("TCP bloat link facts expose the competing Cubic window", () => {
	const link = {
		delay_ms: 20,
		jitter_ms: 0,
		loss_pct: 0,
		bits_per_second: 4_000_000,
		queue_ms: 1000,
		batch: null,
		steps: [],
		cross_traffic: {
			protocol: "tcp" as const,
			cc: "cubic" as const,
			start_s: 10,
			stop_s: 25,
			flows: 1,
			min_peak_backlog_ratio: 0.8,
		},
	};
	expect(facts(link)).toEqual(["4 Mbps", "1 s queue", "20 ms each way", "competing TCP Cubic 10–25 s"]);
});

test("comparator selection is alphabetical and respects the requested mode", () => {
	const key = Object.keys(run.scenarios)[0];
	const config = comparison(run, key);
	const group = config.modes[0];
	expect(group.stacks.map((stack) => stack.label)).toEqual(
		[...group.stacks.map((stack) => stack.label)].sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" })),
	);
	const picked = select(
		config,
		new URLSearchParams({ mode: group.mode, a: group.stacks[1].id, b: group.stacks[0].id, seed: "2" }),
	);
	expect(picked?.pair.map((stack) => stack.id)).toEqual([group.stacks[1].id, group.stacks[0].id]);
	expect(picked?.pair[0].folder).toContain(`/${group.mode}/2/`);
	expect(select(config, new URLSearchParams("a=bogus&seed=999"))?.pair.map((stack) => stack.id)).toEqual(
		group.stacks.slice(0, 2).map((stack) => stack.id),
	);
	expect(select({ ...config, modes: [] }, new URLSearchParams())).toBeUndefined();
	for (const mode of ["sender", "receiver"] as const) {
		const only = { ...config, modes: [{ ...group, mode }] };
		const missing = mode === "sender" ? "receiver" : "sender";
		expect(select(only, new URLSearchParams({ mode: missing }))).toBeUndefined();
		expect(select(only, new URLSearchParams({ mode }))?.mode).toBe(mode);
		expect(select(only, new URLSearchParams())?.mode).toBe(mode);
		expect(select(only, new URLSearchParams("mode=unsupported"))?.mode).toBe(mode);
	}
});

test("the wire series uses origin-relative milliseconds and per-direction outermost counters", () => {
	const first = JSON.stringify({
		time_ms: 1000,
		up: { bytes: 100, drops: 1, backlog: 123 },
		down: { bytes: 200, drops: 2, backlog: 0 },
	});
	const second = JSON.stringify({
		time_ms: 1125,
		up: { bytes: 200, drops: 3, backlog: 0 },
		down: { bytes: 450, drops: 3, backlog: 12 },
	});
	expect(intervals([first, second].join("\n"), "sender", 1)).toEqual([{ from: 0, to: 0.125, bps: 6400, drops: 2 }]);
	expect(intervals([first, second].join("\n"), "receiver", 1)).toEqual([{ from: 0, to: 0.125, bps: 16000, drops: 1 }]);
	expect(() => intervals(first, "sender", 1)).toThrow("Missing wire samples");
	expect(() => intervals([second, first].join("\n"), "sender", 1)).toThrow("Wire counters went backwards");
	expect(() => intervals('{"up":{}}', "sender", 1)).toThrow("Invalid wire counters");
});

test("receipt commands select the exact A/V and Voice cells", () => {
	expect(command("av", "moq-js-direct/livetok-parity/low-bw/sender", 3)).toContain(
		"runner .tmp/reproduce/moq-js-direct/livetok-parity/low-bw/sender/3 --adapter moq-js-direct --suite livetok-parity --scenario low-bw --mode sender --seed 3",
	);
	expect(command("voice", "moq-js-direct/nat-rebind/sender", 2)).toContain(
		"runner.voice .tmp/reproduce/moq-js-direct/nat-rebind/sender/2 --adapter moq-js-direct --profile nat-rebind --seed 2",
	);
});

/** The median of one metric in a copy of a cell. */
function changed(cell: { summary: Record<string, unknown> }, key: string, median: number | null) {
	const copy = structuredClone(cell) as Extract<(typeof run.cells)[string], { status: "ok" }>;
	copy.summary[key] = median === null ? null : { median, iqr: 0, min: median, max: median };
	return copy;
}

/** What says how much came at all. `AGENTS.md` Rule 7 keeps faces and colors to these. */
const WHOLE = [
	"video.frames_received_pct",
	"video.freeze_pct",
	"audio.audio_coverage_pct",
	"audio.silence_pct",
	"uplink.speech_coverage_pct",
	"uplink.trailing_lost_ms",
	"downlink.speech_coverage_pct",
	"downlink.audio_coverage_pct",
	"aec.speech_coverage_pct",
];

/** Whether a call of this cell was lost, by the number that every other call has. */
function lost(cell: { summary: Record<string, unknown> }, key: string): boolean {
	const came = {
		video: "video.latency_ms.p95",
		audio: "audio.latency_ms.p95",
		uplink: "uplink.end_of_turn_ms",
		downlink: "downlink.latency_ms.p95",
	};
	const other = came[key.split(".")[0] as keyof typeof came];
	return other !== undefined && other !== key && cell.summary[other] === null;
}

test("only missing media is ever judged, and never as better than what else is missing", () => {
	const seen = new Set<Tone>();
	const judged = new Set<string>();
	for (const from of [run, voices[0]]) {
		for (const key of Object.keys(from.metrics)) {
			const paired = companions(from, key);
			for (const cell of Object.values(from.cells)) {
				if (cell.status !== "ok" || cell.summary[key] === undefined) continue;
				const tone = severity(from, cell, key);
				// A number that nobody could measure is an outage, whatever it is.
				expect(severity(from, changed(cell, key, null), key)).toBe(3);
				if (cell.summary[key] === null) continue;
				expect([key, tone !== undefined]).toEqual([key, WHOLE.includes(key)]);
				const gone = lost(cell, key);
				if (gone) expect([key, tone ?? 3]).toEqual([key, 3]);
				if (tone !== undefined) {
					judged.add(key);
					seen.add(tone);
					expect(tone).toBeGreaterThanOrEqual(judge(key, cell.summary[key]?.median));
				}
				// Each shortfall is said, as bad as it is, and nothing else is.
				const short = paired
					.filter((other) => !gone || other !== "uplink.trailing_lost_ms")
					.map((other) => judge(other, cell.summary[other]?.median))
					.filter((each) => each > 0);
				expect(shortfalls(from, cell, key).map((each) => each.tone)).toEqual(gone ? [3, ...short] : short);
				for (const other of paired) {
					// However good the number, a companion that was never measured is broken, and said.
					const worse = changed(cell, other, null);
					expect(shortfalls(from, worse, key).some((each) => each.tone === 3)).toBe(true);
					if (tone === undefined) continue;
					expect(tone).toBeGreaterThanOrEqual(judge(other, cell.summary[other]?.median));
					expect([key, other, severity(from, worse, key)]).toEqual([key, other, 3]);
				}
			}
		}
	}
	expect([...seen].sort()).toEqual([0, 1, 2, 3]);
	expect([...judged].sort()).toEqual([...WHOLE].sort());
	expect(companions(run, "video.vmaf.mean")).toEqual(["video.frames_received_pct", "video.freeze_pct"]);
	expect(companions(run, "audio.audio_coverage_pct")).toEqual(["audio.silence_pct"]);
	expect(companions(run, "video.freeze_pct")).toEqual(["video.frames_received_pct"]);
	// A turn or a reply that lost a third of its words was not on time.
	expect(companions(voices[0], "uplink.end_of_turn_ms")).toContain("uplink.speech_coverage_pct");
	expect(companions(voices[0], "downlink.latency_ms.p95")).toContain("downlink.speech_coverage_pct");
});

test("one lost call is never hidden by the median of the others", () => {
	const cases = [
		[run, "video.latency_ms.p95", ["video.freeze_pct", "video.vmaf.mean"], "1 of 3 got nothing"],
		[run, "audio.latency_ms.p95", ["audio.audio_coverage_pct"], "1 of 3 got nothing"],
		[voices[0], "uplink.end_of_turn_ms", ["uplink.speech_coverage_pct", "uplink.wer"], "1 of 3 cut short"],
		[voices[0], "downlink.latency_ms.p95", ["downlink.speech_coverage_pct"], "1 of 3 got nothing"],
	] as const;
	for (const [from, came, keys, said] of cases) {
		const fine = Object.values(from.cells).find(
			(cell) =>
				cell.status === "ok" &&
				cell.summary[came] &&
				keys.every((key) => cell.summary[key] && !severity(from, cell, key)),
		);
		if (fine?.status !== "ok") throw new Error(`no cell has ${came}`);
		const cell = changed(fine, came, null);
		cell.seeds[Object.keys(cell.seeds)[1]].metrics[came] = null;
		for (const key of keys) {
			expect(shortfalls(from, fine, key)).toEqual([]);
			expect(shortfalls(from, cell, key)).toEqual([{ text: said, tone: 3 }]);
			expect([key, severity(from, cell, key)]).toEqual([key, WHOLE.includes(key) ? 3 : undefined]);
		}
	}
	// Reply delay metrics whose own null readout says "never" never double-print "got nothing".
	const reply = Object.values(voices[0].cells).find(
		(cell) =>
			cell.status === "ok" &&
			cell.summary["downlink.latency_ms.p95"] &&
			cell.summary["downlink.ttfa_ms"] &&
			!severity(voices[0], cell, "downlink.speech_coverage_pct"),
	);
	if (reply?.status !== "ok") throw new Error("no reply cell");
	const lostReply = changed(changed(reply, "downlink.latency_ms.p95", null), "downlink.ttfa_ms", null);
	expect(shortfalls(voices[0], lostReply, "downlink.ttfa_ms")).toEqual([]);
});

test("one call of a cell reads as that call alone", () => {
	const cell = Object.values(voices[0].cells).find((each) => each.status === "ok");
	if (cell?.status !== "ok") throw new Error("the synthetic run measured nothing");
	for (const seed of Object.keys(cell.seeds)) {
		const one = alone(cell, Number(seed));
		expect(Object.keys(one.summary)).toEqual(Object.keys(cell.summary));
		for (const key of Object.keys(cell.summary))
			expect(one.summary[key]?.median ?? null).toBe(cell.seeds[seed].metrics[key]);
	}
});

test("a number is judged worse the worse it is, and only on a scale that exists", () => {
	const tones = (key: string, values: number[]) => values.map((value) => judge(key, value));
	expect(tones("video.freeze_pct", [0, 2, 2.1, 10, 10.1, 25, 25.1])).toEqual([0, 0, 1, 1, 2, 2, 3]);
	expect(tones("uplink.speech_coverage_pct", [100, 98, 97.9, 90, 89.9, 75, 74.9])).toEqual([0, 0, 1, 1, 2, 2, 3]);
	expect(judge("uplink.trailing_lost_ms", null)).toBe(3);
	for (const key of ["video.latency_ms.p95", "video.vmaf.mean", "uplink.wer", "link.bitrate_bps"])
		expect(() => judge(key, 1)).toThrow("no scale says how bad");
});

test("a mark is as big as its number", () => {
	const across = (path: string) => [...path.matchAll(/[ML ]?(-?[\d.]+) -?[\d.]+/g)].map(([, x]) => Number(x));
	const wide = (path: string) => Math.max(...across(path)) - Math.min(...across(path));
	const lines = (value: number) => laps(value, 4).ink.match(/M/g)?.length;
	// One line for each second, then an arrow.
	expect([0.2, 1, 1.4, 2.5, 3, 13].map(lines)).toEqual([1, 1, 2, 3, 3, 4]);
	for (const share of [0.1, 0.25, 0.5, 0.75, 1])
		expect(Math.abs(wide(laps(share, 4).ink) - 54 * share)).toBeLessThan(2);
	expect([0, 1, 4, 5, 12, 17, 40].map((count) => tally(count, 4).ink.match(/M/g)?.length ?? 0)).toEqual([
		0, 1, 4, 5, 12, 17, 20,
	]);
	const tall = (share: number) => {
		const down = [...thickness(share, 4).ink.matchAll(/[ML][\d.-]+ ([\d.-]+)/g)].map(([, y]) => Number(y));
		return Math.max(...down) - Math.min(...down);
	};
	const heights = [0, 0.05, 0.1, 0.15, 0.2, 0.4, 0.6, 0.8, 1].map(tall);
	expect(heights).toEqual([...heights].sort((a, b) => a - b));
	// Top vertices stay strictly above paired bottom vertices even at tiny shares (low VMAF), and edges clamp cleanly.
	for (const share of [0, 0.05, 0.1, 0.15, 0.2, 0.5, 1]) {
		const pts = [...thickness(share, 4).ink.matchAll(/[ML]([\d.-]+) ([\d.-]+)/g)].map(([, x, y]) => [
			Number(x),
			Number(y),
		]);
		const half = pts.length / 2;
		expect(Number.isInteger(half) && half >= 2).toBeTrue();
		for (let i = 0; i < half; i++) expect(pts[i][1]).toBeLessThan(pts[pts.length - 1 - i][1]);
	}
	const unsorted = ribbon(
		[
			{ from: 20, to: 40, size: 0.5 },
			{ from: -5, to: 10, size: 0.1 },
		],
		20,
		7,
	);
	expect(unsorted.ink).not.toContain("NaN");
	expect(voice([], 100, 40, 1)).toBe("");
	expect(voice([0.5], 100, 40, 1)).not.toContain("NaN");
	// An unclosed 100% loss step returns undefined instead of throwing.
	const unclosed = {
		scenarios: {
			bad: { links: { up: { steps: [{ at_s: 1, loss_pct: 100 }] } } },
		},
	} as never;
	expect(voiceOutage(unclosed, { scenario: "bad", seed: 1 } as never)).toBeUndefined();
	// Every mark fits its box.
	for (const { ink } of [laps(99, 1), tally(99, 1), thickness(1, 1)])
		for (const [, x, y] of ink.matchAll(/(-?[\d.]+) (-?[\d.]+)/g)) {
			expect(Number(x)).toBeWithin(0, MARK[0]);
			expect(Number(y)).toBeWithin(0, MARK[1]);
		}
});

test("every color that carries words is readable on the page", () => {
	const css = readFileSync(join(site, "src/styles/global.css"), "utf8");
	const color = (name: string) => css.match(new RegExp(`--${name}: (#[0-9a-f]{6});`))?.[1] ?? name;
	const light = (hex: string) => {
		const [r, g, b] = [1, 3, 5]
			.map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
			.map((part) => (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4));
		return 0.2126 * r + 0.7152 * g + 0.0722 * b;
	};
	// No protocol looks graded, and no grade looks like a protocol. Distances are in OKLab.
	const lab = (hex: string) => {
		const [r, g, b] = [1, 3, 5]
			.map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
			.map((part) => (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4));
		const [l, m, s] = [
			0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
			0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
			0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b,
		].map(Math.cbrt);
		return [
			0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
			1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
			0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
		];
	};
	for (const protocol of Object.keys(PROTOCOLS))
		for (const tone of ["tone-1", "tone-2", "tone-3"]) {
			const [one, other] = [lab(color(protocol)), lab(color(tone))];
			expect([protocol, tone, Math.hypot(...one.map((part, i) => part - other[i])) > 0.1]).toEqual([
				protocol,
				tone,
				true,
			]);
		}
	// Nothing missing is as plain as the text, so it praises nobody.
	expect(color("tone-0")).toBe(color("text"));
	const paper = light(color("paper"));
	for (const name of ["ink", "text", "soft", "tone-0", "tone-1", "tone-2", "tone-3", ...Object.keys(PROTOCOLS)])
		expect([name, (light(color(name)) + 0.05) / (paper + 0.05) >= 4.5]).toEqual([name, true]);
});

const point = (id: number, epoch: number, schema_version: number, value: number | null = 1): Point => ({
	run_id: `${id}`,
	runIndex: id,
	at: `2020-0${id}-01T00:00:00Z`,
	epoch,
	schema_version,
	gap: null,
	versions: null,
	values: { x: value === null ? null : [value, value, value] },
});

test("only consecutive observed pins in one epoch and schema can change", () => {
	const first = { ...point(1, 1, 4), versions: { moq: "a", chromium: "1" } };
	const changed = { ...point(2, 1, 4), versions: { moq: "b", chromium: "2" } };
	const same = { ...point(3, 1, 4), versions: { ...changed.versions } };
	const schema = { ...point(4, 1, 5), versions: { moq: "c" } };
	const epoch = { ...point(5, 2, 5), versions: { moq: "d" } };
	const added = { ...point(6, 2, 5), versions: { livekit: "3" } };
	const unknown = point(7, 2, 5);
	const last = { ...point(8, 2, 5), versions: { livekit: "4" } };
	expect(versionTransitions([first, same]).size).toBe(0);
	expect([...versionTransitions([first, changed, same, schema, epoch, added, unknown, last])]).toEqual([
		[changed, { names: ["chromium", "moq"], lines: ["chromium: 1 → 2", "moq: a → b"] }],
		[added, { names: ["livekit", "moq"], lines: ["livekit: — → 3", "moq: d → —"] }],
	]);
});

test("a line never crosses an epoch or a schema version", () => {
	const points = [point(1, 1, 4), point(2, 1, 4), point(3, 1, 5), point(4, 2, 5), point(5, 2, 5)];
	expect(segments(points).map((segment) => segment.map((found) => found.run_id))).toEqual([
		["1", "2"],
		["3"],
		["4", "5"],
	]);
	// Going back to an old pair of versions is still a new line.
	expect(segments([point(1, 1, 4), point(2, 1, 5), point(3, 1, 4)])).toHaveLength(3);
});

test("a line breaks where nothing was measured", () => {
	const lost = { ...point(3, 1, 4), gap: "void" as const, values: {} };
	const found = strokes([point(1, 1, 4), point(2, 1, 4), lost, point(4, 1, 4), point(5, 1, 4, null)], "x");
	expect(found.map((stroke) => stroke.map(({ point: at }) => at.run_id))).toEqual([["1", "2"], ["4"]]);
});

test("history keeps gaps and orders runs oldest first", () => {
	const [name, cell] = Object.entries(run.cells).find(([, found]) => found.status === "void") ?? [];
	const [adapter, suite, scenario, mode] = (name ?? "").split("/");
	const points = history(runs, `${suite}/${scenario}`)[mode as "sender"][adapter];
	expect(points.map((found) => found.run_id)).toEqual(runs.map((found) => found.run_id).reverse());
	expect(points.map((p) => p.versions)).toEqual(runs.map((r) => r.adapters[adapter].versions).reverse());
	expect(points.at(-1)).toMatchObject({ gap: cell?.status, values: {} });
});

const row = (capture_ms: number, extra = {}) =>
	JSON.stringify({
		capture_ms,
		latency_ms: 100,
		lip_sync_ms: 20,
		fresh: true,
		phase: "steady",
		width: 1280,
		height: 720,
		...extra,
	});

test("the timeline counts frozen time as the grader does", () => {
	const text = [row(1000), row(1033.4), row(1066.8, { fresh: false }), row(1500, { width: 640, height: 360 })].join(
		"\n",
	);
	const found = parse(text, 1);
	expect(found[0]).toMatchObject({ at: 0, video: 100, audio: 120, sync: 20, size: "1280\u00d7720" });
	const still = holds(found, 0, 0.5);
	expect(still).toHaveLength(1);
	expect(still[0].to - still[0].from).toBeCloseTo(0.5 - 0.0334 - 1 / 30, 9);
	const cadence = parse([0, 2, 3, 5].map((i) => row((i * 1000) / 30)).join("\n"), 0);
	expect(holds(cadence, 0, 0.2)).toEqual([]);
	expect(holds(cadence, 0, 0.35)).toHaveLength(1);
	expect(sizes(found, 0.6).map(({ size }) => size)).toEqual(["1280\u00d7720", "640\u00d7360"]);
	expect(seconds(found, 0, 1)[0]).toMatchObject({ frames: 3, video: 100, audio: 120 });
});

test("a missing end counts as frozen, however late the last picture came", () => {
	// Three seconds, whose last picture was sent at 1.5 s and shown 2 s late. A repeat follows.
	const found = parse([row(3500, { latency_ms: 2000 }), row(4600, { fresh: false })].join("\n"), 0);
	const end = finish(found, 3);
	expect(end).toBe(5);
	expect(holds(found, 3.5, end).at(-1)?.to).toBe(5);
	expect(seconds(found, 0, end).map(({ frozen }) => Number(frozen.toFixed(2)))).toEqual([1, 1, 1, 0.97, 1]);
	expect(finish([], 3)).toBe(3);
});

/** Made-up calls of 2 s after a 1 s warmup, with lost pictures, repeats, a queue that comes and goes, and two sizes. */
function calls(count: number) {
	let state = 7;
	const random = () => {
		state = (state * 48271) % 2147483647;
		return state / 2147483647;
	};
	return Array.from({ length: count }, () => {
		const [loss, swing] = [random() * 0.9, random() * 900];
		const turn = random() * 9;
		let shown = 0;
		return Array.from({ length: 90 }, (_, frame) => {
			const due = (frame * 1000) / 30;
			const latency_ms = Math.max(60 + swing * (1 + Math.sin(frame / 9 + turn)), shown - due);
			if (random() < loss) return undefined;
			shown = due + latency_ms;
			const phase = frame < 30 ? "warmup" : "steady";
			return {
				capture_ms: shown,
				latency_ms,
				lip_sync_ms: 0,
				fresh: random() > 0.1,
				phase,
				width: 640,
				height: random() > 0.5 ? 360 : 720,
			};
		}).filter((found) => found !== undefined);
	});
}

test("the drawing of a call freezes exactly as long as its grade says, and leaves no moment out", () => {
	const made = calls(200);
	const grader = Bun.spawnSync(
		[
			"python3",
			"-c",
			`import itertools, json, sys
from grader.video import FRAME_MS, freeze, playout_end, playout_start
for rows in json.load(sys.stdin):
    start, end = playout_start(rows, 1), playout_end(90, rows)
    changes = [row["capture_ms"] for row in rows if row["fresh"]]
    if not changes or changes[0] > start:
        changes.insert(0, start - FRAME_MS)
    print(json.dumps([start, end, sum(freeze(a, b, start) for a, b in itertools.pairwise([*changes, end]))]))`,
		],
		{ cwd: join(site, ".."), stdin: Buffer.from(JSON.stringify(made)) },
	);
	expect([grader.exitCode, grader.stderr.toString()]).toEqual([0, ""]);
	const wanted = grader.stdout.toString().trim().split("\n");
	expect(wanted).toHaveLength(made.length);
	let froze = 0;
	for (const [i, call] of made.entries()) {
		const rows = parse(call.map((each) => JSON.stringify(each)).join("\n"), 1);
		const drawn = stretches(rows, 1, 2);
		const [start, end, frozen] = JSON.parse(wanted[i]).map((ms: number) => ms / 1000);
		expect([begin(rows, 1), finish(rows, 2)]).toEqual([expect.closeTo(start - 1, 9), expect.closeTo(end - 1, 9)]);
		const still = drawn.filter(({ size }) => size === null).reduce((sum, { from, to }) => sum + to - from, 0);
		expect([i, still]).toEqual([i, expect.closeTo(frozen, 9)]);
		if (frozen) froze++;
		expect(drawn[0].from).toBeCloseTo(begin(rows, 1), 9);
		expect(drawn[drawn.length - 1].to).toBeCloseTo(finish(rows, 2), 9);
		for (const [at, { from }] of drawn.slice(1).entries()) expect(from).toBeCloseTo(drawn[at].to, 9);
	}
	expect(froze).toBeGreaterThan(made.length / 4);
	// A call that never showed a picture stood still throughout.
	expect(stretches([], 1, 2)).toEqual([{ from: 0, to: 2, size: null }]);
});

test("the briefest picture is drawn no wider than it lasted, and a missing one is scribbled", () => {
	const { ink, thin, scribble } = ribbon(
		[
			{ from: 0, to: 100, size: 1 },
			{ from: 100, to: 150, size: null },
			{ from: 150, to: 152, size: 1 },
			{ from: 152, to: 200, size: null },
		],
		26,
		3,
	);
	expect(thin).toBe("M150 0h2v26h-2Z");
	expect(scribble.match(/M/g)).toHaveLength(2);
	const across = [...ink.matchAll(/[ML]([\d.-]+) /g)].map(([, x]) => Number(x));
	// The outline of the pen takes up the rest.
	expect([Math.min(...across), Math.max(...across)]).toEqual([1.5, 98.5]);
	expect(new Set(([0, 1, 2, 3] as const).map((tone) => face(tone, 5).strokes)).size).toBe(4);
});

test("a recording keeps what was said apart from what was heard", () => {
	const sound = (pairs: [number, number][], channels = 2) => {
		const file = Buffer.alloc(44 + 4 * pairs.length);
		file.write("RIFF", 0);
		file.write("WAVEfmt ", 8);
		file.writeUInt32LE(16, 16);
		file.writeUInt16LE(1, 20);
		file.writeUInt16LE(channels, 22);
		file.writeUInt32LE(4, 24);
		file.writeUInt16LE(16, 34);
		file.write("data", 36);
		file.writeUInt32LE(4 * pairs.length, 40);
		for (const [i, [said, heard]] of pairs.entries()) {
			file.writeInt16LE(said, 44 + 4 * i);
			file.writeInt16LE(heard, 46 + 4 * i);
		}
		return file;
	};
	const clip = wav(
		sound([
			[3, 0],
			[-3, 0],
			[0, 5],
			[0, -5],
		]),
	);
	expect([clip.seconds, clip.rate]).toEqual([1, 4]);
	expect(clip.sides.map((side) => loudness(side, clip.rate, 2, 4))).toEqual([
		[3, 0, 0, 0],
		[0, 5, 0, 0],
	]);
	expect(() => wav(sound([[1, 1]], 1))).toThrow("cannot read a WAV");
	expect(() => wav(Buffer.from("not a recording"))).toThrow("not a WAV file");
});

test("wire rates use the media direction, observed sample spacing and warmup clock", () => {
	const sample = (time_ms: number, bytes: number, drops: number) =>
		JSON.stringify({ time_ms, up: { bytes: 20, drops: 1 }, down: { bytes, drops } });
	const data = [sample(30000, 1000, 10), sample(30120, 16000, 12), sample(30200, 16000, 12)].join("\n");
	expect(wire(data, 30, "down").map(({ bps, drops }) => [bps, drops])).toEqual([
		[1000000, 2],
		[0, 0],
	]);
	expect(wire(data, 30, "up")[0]).toMatchObject({ from: 0, bps: 0, drops: 0 });
	expect(() => wire(data.split("\n").reverse().join("\n"), 30, "down")).toThrow();
});

test("the timeline refuses rows it does not know", () => {
	expect(() => parse(JSON.stringify({ frame: 1 }), 0)).toThrow("unknown shape");
	expect(parse(row(5, { latency_ms: null, lip_sync_ms: null, fresh: false }), 0)[0]).toMatchObject({
		video: null,
		audio: null,
	});
	expect(parse("", 0)).toEqual([]);
});

test("a file that did not load is asked for again, and one that did is not", async () => {
	const answers = [Promise.reject(new Error("HTTP 500")), Promise.resolve("rows")];
	let asked = 0;
	const file = keep(() => answers[asked++]);
	await expect(file("1")).rejects.toThrow("HTTP 500");
	expect([await file("1"), await file("1"), asked]).toEqual(["rows", "rows", 2]);
});

function sample(...pairs: [number, number | null, number | null][]) {
	const seeds = Object.fromEntries(pairs.map(([id, x, y]) => [id, { metrics: { x, y } }]));
	return observations({ seeds }, "x", "y");
}

test("correlated and anti-correlated clusters select an observed seed after scaling both axes", () => {
	// The two marginal medians never occur together. Raw L1 would prefer the seed at x=4000.
	for (const sign of [1, -1]) {
		const { points } = sample([1, 0, 5], [2, 4000, 5 - 5 * sign], [3, 10000, 5 + 5 * sign]);
		expect(points[0]).toMatchObject({ seed: 1, x: 0, y: 5 });
		expect(points.some(({ x, y }) => x === 4000 && y === 5)).toBe(false);
	}
});

test("ties, constant axes and partial seeds retain their numeric seed identities", () => {
	const { points, missing } = sample([10, 9, 1], [2, 9, 7], [1, null, 0], [5, 2, null]);
	expect(points.map(({ seed }) => seed)).toEqual([2, 10]);
	expect(missing.map(({ seed }) => seed)).toEqual([1, 5]);
	expect(sample([10, 2, 2], [3, 2, 2], [20, 2, 2]).points[0].seed).toBe(3);
	expect(sample([1, null, 1], [2, 2, null]).points).toEqual([]);
	expect(sample([1, null, 1], [5, 0, 0]).points[0]).toMatchObject({ seed: 5, x: 0, y: 0 });
});

test("cards keep receiver evidence and CPU maxima within the requested scenario", () => {
	const local = structuredClone(run);
	const key = "livetok-parity/bw-drop";
	const id = "webrtc-livekit-sfu";
	const prefix = `${id}/${key}/`;
	local.cells[`${prefix}sender`] = { status: "void", reason: "preview" };
	const receiver = local.cells[`${prefix}receiver`];
	if (receiver.status !== "ok") throw new Error("missing receiver");
	receiver.seeds[1].latency_budget = {
		requested_min_ms: 200,
		requested_max_ms: 1000,
		applied_min_ms: 200,
		applied_max_ms: null,
	};
	receiver.seeds[3].cpu_limited_pct = 1.9;
	local.scenarios[key].links.receiver.down.delay_ms = 37;
	const example = () => cards(local, key).find((card) => card.id === id);
	expect(example()?.source?.url).toContain(`${prefix}receiver/1/adapter.json`);
	expect(example()?.facts).toContainEqual([
		"Latency budget",
		"Requested min 200 ms, max 1000 ms. Applied min 200 ms, max not enforced.",
	]);
	expect(example()?.facts).toContainEqual(["Propagation delay", "37 ms on the impaired downlink"]);
	expect(example()?.cpu).toBe(1.9);
	local.cells[`${prefix}receiver`] = { status: "missing", reason: "preview" };
	expect(example()?.source).toBeNull();
});

test("cards read signaling sockets on both ends, including a rebind and LiveKit's missing local address", () => {
	const local = "10.231.0.1:40001";
	const remote = "10.231.0.2:50000";
	expect(
		extras({
			signaling: [{ local, remote, monotonic_ms: 0 }],
			agent: {
				signaling: [
					{ local: remote, remote: local, monotonic_ms: 0 },
					{ local: remote, remote: "10.231.0.3:40001", monotonic_ms: 5002 },
				],
			},
		}),
	).toEqual([["Signaling path", "On impaired link · 10.231.0.2, 10.231.0.1, 10.231.0.3"]]);
	expect(extras({ signaling: [{ local: null, remote: "10.231.0.2:7880", monotonic_ms: 0 }] })).toEqual([
		["Signaling path", "On impaired link · 10.231.0.2"],
	]);
	expect(extras({})).toEqual([["Signaling path", "Not observed"]]);
});

test("cards distinguish video limits from observed targets and ignore Opus renditions", () => {
	expect(extras({ video_codec: "h264" })).toContainEqual(["Video bitrate target", "Not observed"]);
	expect(
		extras({
			video_codec: "h264",
			audio_decoder: "libopus",
			simulcast: { encodings: [{ rid: "q", max_bitrate: 160000 }] },
		}),
	).toEqual([
		["Signaling path", "Not observed"],
		["Audio decoder", "libopus"],
		["Video bitrate limits", "q · 160000 bps"],
	]);
	expect(
		extras({
			publisher_reports: [
				{ renditions: { "0.avc3": { bitrate: 1000 }, "1.opus": { bitrate: 32000 } } },
				{ renditions: { "0.avc3": { bitrate: 3000 }, "video/low": { bitrate: 500 }, audio: { bitrate: 32000 } } },
				{ renditions: { "0.avc3": { bitrate: 2000 } } },
			],
		}),
	).toContainEqual(["Video targets, first / highest observed", "0.avc3 · 1000 / 3000 bps, video/low · 500 / 500 bps"]);
});

test("receipts check both raw files before showing a corpus digest", async () => {
	const corpus = "a".repeat(64);
	const profile = new TextEncoder().encode("seed = 1");
	const report = new TextEncoder().encode(JSON.stringify({ corpus_manifest_sha256: corpus }));
	const digest = (data: Uint8Array) => createHash("sha256").update(data).digest("hex");
	const manifest = { "x/profile.toml": { sha256: digest(profile) }, "x/report.json": { sha256: digest(report) } };
	expect(await hashes("x/", manifest, profile.buffer, report.buffer)).toEqual({ profile: digest(profile), corpus });
	await expect(hashes("x/", manifest, report.buffer, report.buffer)).rejects.toThrow("profile.toml");
	await expect(hashes("x/", manifest, profile.buffer, profile.buffer)).rejects.toThrow("report.json");
	expect(() => command("av", "bad/../clean/sender", 1)).toThrow("Invalid");
});
