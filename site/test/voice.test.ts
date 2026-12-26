// Checks the built Voice pages in dist/ against the run they were built from.

import { expect, test } from "bun:test";
import { join } from "node:path";
import { beside, between, GAPS, readout } from "@/lib/readout";
import { history, lanes } from "@/lib/trend";
import { type Band, made, parse, parts, spans } from "@/lib/voice/delay";
import { canceller, cell as cellOf, dropout, groupOf, notes, page, shown, TABLES, time } from "@/lib/voice/run";
import { read, voice as run, site, texts, voices } from "./fixture";

const dist = join(site, "dist");
const html = await read(dist);
const at = (path: string) => html.get(path) ?? "";
const cells = Object.entries(run.cells).map(([path, cell]) => {
	const [adapter, scenario] = path.split("/");
	return { adapter, scenario, cell, href: page(scenario, adapter), label: run.adapters[adapter].label };
});
const measured = cells.flatMap(({ cell, ...rest }) => (cell.status === "ok" ? [{ ...rest, cell }] : []));
const gaps = cells.flatMap(({ cell, ...rest }) => (cell.status === "ok" ? [] : [{ ...rest, cell }]));
const [LATE, WRONG, HEARD] = ["uplink.end_of_turn_ms", "uplink.wer", "uplink.speech_coverage_pct"];

test("the Voice matrix drops cellular scenarios and blackouts cover both directions", () => {
	expect(Object.keys(run.scenarios)).toHaveLength(26);
	expect(cells).toHaveLength(201);
	expect(run.groups.cellular).toBeUndefined();
	for (const [name, scenario] of Object.entries(run.scenarios)) {
		if (!scenario.blackout_ms) continue;
		for (const link of Object.values(scenario.links)) {
			expect(link.steps.map((step) => step.loss_pct)).toEqual([100, 0]);
		}
		expect(at(page(name))).toContain("Both directions");
	}
});

test("words, lateness and quality always come with what they cost or do not cover", () => {
	const pairs = {
		[WRONG]: [HEARD, LATE, "uplink.trailing_lost_ms"],
		"uplink.entity_accuracy_pct": [HEARD, LATE],
		[LATE]: ["uplink.trailing_lost_ms", WRONG, HEARD],
		"downlink.visqol_mos": ["downlink.audio_coverage_pct", "downlink.silence_pct"],
		"downlink.latency_ms.p95": ["downlink.audio_coverage_pct"],
		"downlink.latency_ms.p99": ["downlink.audio_coverage_pct"],
		"downlink.ttfa_ms": ["downlink.speech_coverage_pct"],
		"uplink.dnsmos_sig": ["uplink.audio_coverage_pct", "uplink.silence_pct"],
		"downlink.dnsmos_ovr": ["downlink.audio_coverage_pct", "downlink.silence_pct"],
		"aec.aecmos_echo": ["aec.speech_coverage_pct", "uplink.silence_pct"],
		"aec.aecmos_deg": ["aec.speech_coverage_pct", "uplink.silence_pct"],
		"aec.erle_db": ["aec.speech_coverage_pct", "aec.double_talk_wer"],
	};
	for (const [key, want] of Object.entries(pairs)) {
		expect([key, ...lanes(run.metrics, key)]).toEqual([key, key, ...want]);
		// A pair without a short name would print as a bare number.
		for (const other of want) expect([other, run.metrics[other].short]).not.toEqual([other, undefined]);
	}
});

test("speech that never came is never on time", () => {
	const dead = measured.find(({ cell }) => cell.summary[LATE] === null);
	if (!dead) throw new Error("the synthetic run lost its dead cell");
	const late = readout(run, dead.cell, LATE);
	expect([late.text, beside(late)]).toEqual(["1 of 3 cut short", "1 of 3 cut short"]);
	expect(at(page(dead.scenario))).toContain("cut short");
	for (const [path, source] of html) expect([path, /(never|none) late/.test(source)]).toEqual([path, false]);
});

/** Every place a chart or table shows these values on one page, as text. */
const rows = (source: string) => [
	...texts(source, ".trade tr[data-tip]"),
	...texts(source, ".pareto td"),
	...texts(source, ".numbers td"),
];

test("every chart and table shows the time and the words together", () => {
	for (const { scenario, adapter, label, cell } of measured) {
		if (cell.summary[WRONG] === undefined) continue;
		const [late, wrong, heard] = [LATE, WRONG, HEARD].map((key) => readout(run, cell, key));
		const has = (text: string, parts: string[]) => parts.every((part) => text.includes(part));
		const where = [scenario, adapter];
		const own = rows(at(page(scenario)));
		if (run.scenarios[scenario].direction === "up")
			expect([
				...where,
				own.some((text) => text.startsWith(label) && has(text, [late.text, wrong.text, beside(heard)])),
			]).toEqual([...where, true]);
		for (const [value, others] of [
			[late, [wrong, heard]],
			[wrong, [heard, late]],
		] as const)
			expect([
				...where,
				own.some(
					(text) =>
						text.startsWith(value.text) &&
						has(
							text,
							others.map((other) => beside(other)),
						),
				),
			]).toEqual([...where, true]);
		const seeds =
			texts(at(page(scenario, adapter)), ".seeds tbody tr").find((text) => text.startsWith(wrong.label)) ?? "";
		wrong.seeds.forEach((_, i) => {
			expect(seeds).toContain(`${wrong.seeds[i]} ${beside(heard, heard.seeds[i])} ${beside(late, late.seeds[i])}`);
		});
	}
});

test("the results page has a row for every stack in every test it charts", () => {
	const home = at("/voice/");
	const found = rows(home);
	for (const { label, cell, scenario } of measured) {
		if (!shown(run, groupOf(run, scenario)).includes(WRONG)) continue;
		const [late, wrong, heard, trailing] = [LATE, WRONG, HEARD, "uplink.trailing_lost_ms"].map((key) =>
			readout(run, cell, key),
		);
		const inChart = found.some(
			(text) =>
				text.startsWith(label) &&
				[late.text, wrong.text, beside(heard), beside(trailing)].every((part) => text.includes(part)),
		);
		const inTable = found.includes(
			`${beside(late)} ${beside(wrong)} ${beside(heard)} ${beside(trailing)} ${late.label} · ${late.range || late.seeds.join(", ")} ${wrong.label} · ${wrong.range || wrong.seeds.join(", ")}`,
		);
		expect([label, scenario, inChart || inTable]).toEqual([label, scenario, true]);
	}
});

test("a stack without a budget has one result per dropout, and says so", () => {
	const sweep = run.groups.budget.scenarios;
	const drops = new Set(sweep.map((name) => dropout(run.scenarios[name]))).size;
	const charts = at("/voice/").match(/<svg[^>]*aria-label="[^"]*">[\s\S]*?<\/svg>/g) ?? [];
	const table = texts(at("/voice/"), ".pareto tbody tr");
	const seen = new Set<boolean>();
	for (const [id, { label, budgeted }] of Object.entries(run.adapters)) {
		seen.add(budgeted);
		const own = sweep.filter((name) => run.cells[cellOf(id, name)]);
		expect([id, own.length]).toEqual([id, budgeted ? sweep.length : drops]);
		// One panel per dropout and score.
		const dots = charts
			.filter((chart) => chart.includes(`aria-label="${label}: `))
			.map((chart) => chart.split('class="dot"').length - 1);
		expect([id, dots.length]).toEqual([id, 2 * drops]);
		if (budgeted) {
			const labels = texts(at("/voice/"), `.pareto svg[aria-label^="${label}: "] text.name`);
			const budgets = own
				.filter((name) => run.cells[cellOf(id, name)].status === "ok")
				.flatMap((name) => Array(2).fill(time(run.scenarios[name].budget_ms)));
			expect(labels.sort()).toEqual(budgets.sort());
		}
		const said = table.filter((text) => text.startsWith(`${label} no budget to set`));
		expect([id, said.length]).toEqual([id, budgeted ? 0 : 2 * drops]);
		if (!budgeted) expect([id, Math.max(...dots)]).toEqual([id, 1]);
	}
	expect(seen.size).toBe(2);
	for (const name of sweep.filter((name) => groupOf(run, name) === "budget"))
		for (const { label, budgeted } of Object.values(run.adapters))
			expect([
				name,
				label,
				texts(at(page(name)), ".fixed")
					.join()
					.includes(label),
			]).toEqual([name, label, !budgeted]);
});

test("echo rows say what removes the echo and where the reply was captured", () => {
	const names = {
		"libwebrtc-aec3 echoCancellation+noiseSuppression": "Chromium AEC3",
		"browser-default": "Chromium AEC3",
		"browser-baseline": "no canceller",
		off: "no canceller",
		none: "no canceller",
		"sonora 1.2": "sonora 1.2",
	};
	for (const [mode, name] of Object.entries(names)) expect(canceller(mode)).toBe(name);
	const echo = measured.filter(({ scenario }) => scenario === "aec");
	expect(echo.length).toBeGreaterThan(0);
	const stacks = texts(at("/voice/"), "main .numbers tbody th");
	for (const { adapter, label, href } of echo) {
		expect(stacks).toContain(`${label} ${adapter.startsWith("moq-") ? "no canceller" : "Chromium AEC3"}`);
		expect(texts(at(href), "main dd")).toContain("In the simulated room, where the microphone hears it too");
	}
});

test("only questions with tests get a section", () => {
	expect(texts(at("/voice/"), "main h2")).toEqual(Object.values(run.groups).map((group) => group.label));
	for (const [name, group] of Object.entries(run.groups)) {
		expect([name, group.scenarios.length > 0]).toEqual([name, true]);
		expect(group.scenarios.some((scenario) => cells.some((cell) => cell.scenario === scenario))).toBe(true);
	}
	// This epoch has no interruptions, so nothing may promise them.
	expect(at("/voice/")).not.toContain("Interrupting the agent");
});

test("gaps say what they are, everywhere", () => {
	expect(gaps.map(({ cell }) => cell.status).sort()).toEqual(["failed", "missing", "void"]);
	for (const { scenario, adapter, label, cell } of gaps) {
		const text = GAPS[cell.status];
		expect(texts(at(page(scenario)), ".trade tr").concat(texts(at(page(scenario)), ".numbers tr"))).toContain(
			`${label} ${text} ${cell.reason}`,
		);
		const [said] = texts(at(page(scenario, adapter)), "main .gap");
		expect(said).toStartWith(text);
		expect(said).toEndWith(cell.reason);
	}
});

test("a page's transcript is the one the grader scored", () => {
	const plain = (text: string) => text.replace(/\s+/g, " ").trim();
	for (const { href, cell, scenario } of measured) {
		const source = at(href);
		const found = texts(source, ".take .words");
		const [cut, added] = [texts(source, ".take .words del"), texts(source, ".take .words ins")];
		expect([href, found.length]).toEqual([href, run.seeds.length]);
		const slips = Object.values(cell.seeds).flatMap((seed) => seed.errors);
		expect(cut).toEqual(slips.flatMap((slip) => ("word" in slip ? [run.caller.words[slip.word]] : [])));
		expect(added).toEqual(slips.flatMap((slip) => slip.heard ?? []));
		run.seeds.forEach((seed, i) => {
			const errors = cell.seeds[seed].errors;
			if (!errors.length) expect(found[i]).toBe(plain(run.caller.words.join(" ")));
			// The error rate is these errors over the caller's words, wherever the score covers the same speech.
			const wer = cell.seeds[seed].metrics[WRONG];
			if (wer !== undefined)
				expect([href, errors.length / run.caller.words.length]).toEqual([href, expect.closeTo(wer ?? -1, 6)]);
		});
		expect(scenario in run.scenarios).toBe(true);
	}
});

test("both turns can be heard, and the chart follows the one the test drops", () => {
	const seen = new Set<string>();
	for (const { href, adapter, scenario } of measured) {
		const { direction } = run.scenarios[scenario];
		seen.add(direction);
		const clips = direction === "down" ? ["reply.wav", "conversation.wav"] : ["conversation.wav", "reply.wav"];
		const log = direction === "down" ? "reply-timeline.jsonl" : "voice-timeline.jsonl";
		const source = at(href);
		const players = [...source.matchAll(/<audio [^>]*>/g)].map(([tag]) => tag);
		const file = (tag: string) => tag.match(/src="[^"]*\/([^"/]+)"/)?.[1];
		expect([href, players.map(file)]).toEqual([href, clips.flatMap((clip) => run.seeds.map(() => clip))]);
		expect(players.filter((tag) => tag.includes("data-chart")).map(file)).toEqual(run.seeds.map(() => clips[0]));
		const charted = [...source.matchAll(/<a [^>]*data-timeline="\d+"[^>]*>([^<]*)</g)].map(([, name]) => name);
		expect([href, charted]).toEqual([href, run.seeds.map(() => log)]);
		for (const seed of run.seeds)
			expect(at(page(scenario))).toContain(`${adapter}/${scenario}/sender/${seed}/${clips[0]}"`);
	}
	expect([...seen].sort()).toEqual(["down", "up"]);
});

test("what is not equal is said beside the numbers it touches", () => {
	const all = at("/voice/data/");
	const plain = (text: string) => text.replace(/[^\w ]/g, "");
	for (const note of run.notes) {
		expect(plain(texts(all, "main .notes li").join(" "))).toContain(plain(note.about));
		for (const [id, group] of Object.entries(run.groups)) {
			if (notes(run, id, shown(run, id)).includes(note))
				expect(plain(texts(at("/voice/"), "main .notes li").join(" "))).toContain(plain(note.about));
			for (const scenario of group.scenarios) {
				const here = plain(texts(at(page(scenario)), "main .notes li").join(" "));
				if (notes(run, id, run.scenarios[scenario].metrics).includes(note)) expect(here).toContain(plain(note.about));
			}
		}
	}
	// The MoQ encoder's head start is said wherever the score it helps is.
	const opus = run.notes.find((note) => note.url?.endsWith("/13582"));
	if (!opus) throw new Error("the Opus note is gone");
	for (const { href, adapter, cell } of measured)
		if (adapter.startsWith("moq-js") && cell.summary["downlink.visqol_mos"] !== undefined)
			expect([href, at(href).includes(opus.url ?? "")]).toEqual([href, true]);
});

test("every metric has a place, and lateness comes before words", () => {
	const placed = TABLES.flatMap((table) => table.keys);
	for (const key of Object.keys(run.metrics)) expect(placed).toContain(key);
	expect(placed.indexOf(LATE)).toBeLessThan(placed.indexOf(WRONG));
	// Trends opens on the first metric, so the test it opens on must measure that.
	const [metric, scenario] = [/<option value="([^"]+)"/, /<option value="([^"]+)" selected/].map(
		(start) => at("/voice/trends/").match(start)?.[1] ?? "",
	);
	expect([metric, run.scenarios[scenario]?.metrics.includes(metric)]).toEqual([LATE, true]);
});

test("trends have every test, with gaps where a run had them", async () => {
	for (const scenario of Object.keys(run.scenarios)) {
		const served = await Bun.file(join(dist, `voice/trends/${scenario}.json`)).json();
		expect(served).toEqual(JSON.parse(JSON.stringify(history(voices, scenario))));
	}
	const [{ adapter, scenario, cell }] = gaps;
	expect(
		history(voices, scenario)
			.sender[adapter].map((point) => point.gap)
			.at(-1),
	).toBe(cell.status);
});

const ticks = (...delays: (number | null)[]) =>
	delays
		.map((latency_ms, sample_10ms) => JSON.stringify({ sample_10ms, latency_ms, matched: latency_ms !== null }))
		.join("\n");

test("the delay chart keeps what was lost apart from what was late", () => {
	// The seventh row is past the sentence, as when an echo test's reply runs on.
	const found = parse(ticks(80, 90, null, null, 1500, null, null), 0.06);
	expect(found.map(({ delay }) => delay)).toEqual([80, 90, null, null, 1500, null]);
	const near = (list: { from: number; to: number }[]) => list.map(({ from, to }) => [from.toFixed(2), to.toFixed(2)]);
	expect(near(spans(found, true))).toEqual([
		["0.02", "0.04"],
		["0.05", "0.06"],
	]);
	expect(near(spans(found, false))).toEqual([
		["0.00", "0.02"],
		["0.04", "0.05"],
	]);
	expect(parts(found, 0.03)).toEqual([
		{ at: 0, arrived: 2 / 3, low: 80, high: 90 },
		{ at: 0.03, arrived: 1 / 3, low: 1500, high: 1500 },
	]);
	expect(parts(parse(ticks(null), 0.01), 0.03)).toEqual([{ at: 0, arrived: 0, low: null, high: null }]);
});

test("a reply's outage marks the speech made during it, not the same seconds of the clip", () => {
	const reply = parse(ticks(...Array(799).fill(80)), 7.99); // 400 chunks of 20 ms, the last one half full.
	const made20 = (speed: number) => Array.from({ length: 400 }, (_, i) => 7000 + (20 * i) / speed);
	const down = [{ from: 0.5, to: 1, label: "down" }];
	const near = (bands: Band[]) => bands.map(({ from, to }) => [from.toFixed(2), to?.toFixed(2)]);
	expect(near(made(down, made20(1), reply))).toEqual([["0.50", "1.00"]]);
	expect(near(made(down, made20(5), reply))).toEqual([["2.50", "5.00"]]);
	// The agent finished before the line came back, or before it dropped.
	expect(near(made(down, made20(10), reply))).toEqual([["5.00", undefined]]);
	expect(made(down, made20(20), reply)).toEqual([]);
	expect(() => made(down, made20(1).slice(1), reply)).toThrow("399 hand-offs do not match 799 timeline rows");
});

test("the delay chart refuses rows it does not know", () => {
	expect(() => parse(ticks(80).replace("sample_10ms", "sample_20ms"), 0.01)).toThrow("unknown shape");
	expect(() => parse(`${ticks(80)}\n${ticks(80)}`, 0.02)).toThrow("row 1 has an unknown shape");
	expect(() => parse(ticks(80).replace("80", '"80"'), 0.01)).toThrow("unknown shape");
	expect(() => parse(ticks(80), 0.02)).toThrow("stops after 1 of 2 rows");
	expect(between(850, 1230, run.metrics[LATE])).toBe("850\u00a0ms to 1.23\u00a0s");
});
