// Checks the built Voice pages in dist/ against the run they were built from.

import { expect, test } from "bun:test";
import { join } from "node:path";
import { alone, middle, where } from "@/lib/evidence";
import { cards } from "@/lib/method";
import { beside, between, GAPS, readout } from "@/lib/readout";
import { severity, shortfalls } from "@/lib/severity";
import { history, lanes } from "@/lib/trend";
import { columns, spoken, takes } from "@/lib/voice/chart";
import { type Band, made, parse, parts, spans } from "@/lib/voice/delay";
import {
	addressChange,
	canceller,
	cell as cellOf,
	conditions,
	notes,
	page,
	price,
	settings,
	shown,
	tests,
	time,
} from "@/lib/voice/run";
import { acceptVoice, rawVoice, read, voice as run, site, texts, voices } from "./fixture";

const dist = join(site, "dist");
const html = await read(dist);
const callerLimits = [100, 1000, 5000];
const at = (path: string) => html.get(path) ?? "";
const cells = Object.entries(run.cells).map(([path, cell]) => {
	const [adapter, scenario] = path.split("/");
	return { adapter, scenario, cell, href: page(scenario, adapter), label: run.adapters[adapter].label };
});
const measured = cells.flatMap(({ cell, ...rest }) => (cell.status === "ok" ? [{ ...rest, cell }] : []));
const gaps = cells.flatMap(({ cell, ...rest }) => (cell.status === "ok" ? [] : [{ ...rest, cell }]));
const home = at("/voice/");
const [LATE, ARRIVED, WRONG, HEARD] = [
	"uplink.end_of_turn_ms",
	"uplink.speech_arrived_ms",
	"uplink.wer",
	"uplink.speech_coverage_pct",
];

test("the Voice matrix drops cellular scenarios and blackouts cover both directions", () => {
	expect(run.epoch).toBe(4);
	expect(Object.keys(run.scenarios)).toHaveLength(32);
	expect(cells).toHaveLength(207);
	expect(run.groups.reply.scenarios).toEqual([
		"tts-blackout-500-start",
		"tts-blackout-500-mid",
		"tts-blackout-1500-start",
		"tts-blackout-1500-mid",
	]);
	expect(run.groups.cellular).toBeUndefined();
	for (const [name, scenario] of Object.entries(run.scenarios)) {
		if (!scenario.blackout_ms) continue;
		for (const link of Object.values(scenario.links)) {
			expect(link.steps.map((step) => step.loss_pct)).toEqual([100, 0]);
		}
		expect(at(page(name))).toContain("Both directions");
	}
});

test("a Voice card names an idle decoder on an unanswered call", () => {
	const local = structuredClone(run);
	const [{ adapter, scenario }] = measured.filter(({ scenario }) => scenario === "nat-rebind");
	const cell = local.cells[`${adapter}/${scenario}/sender`];
	if (cell.status !== "ok") throw Error("missing call");
	const seed = cell.seeds[local.seeds[0]];
	seed.decoder = null;
	expect(cards(local, scenario).find(({ id }) => id === adapter)?.facts).toContainEqual([
		"Audio encoder / decoder",
		`${seed.encoder} / Never ran`,
	]);
});

test("a call says what became of its address, if its epoch asked", () => {
	const moved = { rebinds: 1, rebind_ms: 5001.63, rebind_detected_ms: 5027.3 };
	expect(addressChange(moved)).toEqual([
		["Address changed", "5.00\u00a0s into the turn"],
		["Stack noticed", "5.03\u00a0s into the turn"],
		["Agent saw the new address", "Yes"],
	]);
	// Noticing is not following.
	expect(
		addressChange({ ...moved, rebinds: 0 })
			.map(([, says]) => says)
			.slice(1),
	).toEqual(["5.03\u00a0s into the turn", "Never"]);
	expect(
		addressChange({ ...moved, rebinds: 0, rebind_detected_ms: null })
			.map(([, says]) => says)
			.slice(1),
	).toEqual(["Not detected", "Never"]);
	expect(addressChange({})).toEqual([]);
	// Epoch 3 never recorded it.
	const [cell] = measured.filter(({ scenario }) => scenario === "nat-rebind");
	const recorded = "rebinds" in Object.values(cell.cell.seeds)[0];
	expect(at(cell.href).includes("Agent saw the new address")).toBe(recorded);
});

test("words, lateness and quality always come with what they cost or do not cover", () => {
	const pairs = {
		[WRONG]: [HEARD, LATE, ARRIVED, "uplink.trailing_lost_ms"],
		"uplink.entity_accuracy_pct": [HEARD, LATE, ARRIVED],
		[LATE]: [ARRIVED, "uplink.trailing_lost_ms", WRONG, HEARD],
		[ARRIVED]: [LATE, "uplink.trailing_lost_ms", WRONG, HEARD],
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

/** Every bar of a page's charts, with the cell it leads to and all it says. */
function bars(source: string) {
	const links = [...source.matchAll(/<a class="run[^"]*" href="\/voice\/([^/]+)\/([^/]+)\/"/g)];
	return texts(source, "a.run").map((text, i) => {
		const [, scenario, adapter] = links[i];
		return { scenario, adapter, text, title: text.slice(0, text.indexOf(":")) };
	});
}

test("every chart and table shows the time and the words together", () => {
	for (const { scenario, adapter, label, cell } of measured) {
		if (cell.summary[WRONG] === undefined) continue;
		const [late, arrived, wrong, heard, trailing] = [LATE, ARRIVED, WRONG, HEARD, "uplink.trailing_lost_ms"].map(
			(key) => readout(run, cell, key),
		);
		const has = (text: string, parts: string[]) => parts.every((part) => text.includes(part));
		const call = [scenario, adapter];
		const own = texts(at(page(scenario)), ".numbers td");
		if (run.scenarios[scenario].direction === "up" && scenario !== "aec") {
			const all = bars(at(page(scenario)));
			const [bar, ...more] = all.filter((bar) => bar.scenario === scenario && bar.adapter === adapter);
			expect([...call, more.length]).toEqual([...call, 0]);
			expect(bar.title).toStartWith(label);
			const times = cell.summary[LATE] ? [late.text, `${arrived.label}: ${arrived.text}`] : ["lost"];
			expect([...call, bar.text, has(bar.text, [...times, wrong.text, beside(heard), beside(trailing)])]).toEqual([
				...call,
				bar.text,
				true,
			]);
		}
		for (const [value, others] of [
			[late, [wrong, heard]],
			[wrong, [heard, late]],
		] as const)
			expect([
				...call,
				own.some(
					(text) =>
						text.startsWith(value.text) &&
						has(
							text,
							others.map((other) => beside(other)),
						),
				),
			]).toEqual([...call, true]);
		const seeds =
			texts(at(page(scenario, adapter)), ".seeds tbody tr").find((text) => text.startsWith(wrong.label)) ?? "";
		wrong.seeds.forEach((_, i) => {
			expect(seeds).toContain(`${wrong.seeds[i]} ${beside(heard, heard.seeds[i])} ${beside(late, late.seeds[i])}`);
		});
	}
});

test("a bar is as long as the turn is late, and its solid part as the speech was", () => {
	let waits = 0;
	const lanes = columns(run).flatMap(({ name }) => [
		...at(page(name)).matchAll(
			/<a class="run" href="\/voice\/([^/]+)\/([^/]+)\/".*?<span class="late track".*?<\/span>/gs,
		),
	]);
	for (const [source, scenario, adapter] of lanes) {
		const cell = run.cells[cellOf(adapter, scenario)];
		if (run.scenarios[scenario].direction !== "up" || cell.status !== "ok") continue;
		const [late, arrived] = [LATE, ARRIVED].map((key) => cell.summary[key]?.median);
		const [wait, solid] = [/<i class="wait" style="width:([\d.]+)%/, /<i style="width:([\d.]+)%/].map((found) =>
			Number(source.match(found)?.[1] ?? 0),
		);
		if (typeof late !== "number" || typeof arrived !== "number") {
			expect([scenario, adapter, wait, solid]).toEqual([scenario, adapter, 0, 0]);
			continue;
		}
		if (wait) waits++;
		// The two parts keep the proportion of the two numbers, to the rounding of a hundredth of the track.
		expect(Math.abs(solid * late - (wait + solid) * arrived)).toBeLessThan(0.02 * late);
	}
	expect(waits).toBeGreaterThan(0);
	expect(waits).toBeLessThan(lanes.length);
});

test("every caller test runs at the same max latencies, and a stack without one runs it once", () => {
	const seen = new Set<boolean>();
	for (const [id, { scenarios }] of Object.entries(run.groups)) {
		if (id === "echo") continue;
		const own = tests(run, scenarios);
		expect([id, own.flatMap(({ limits }) => limits.map(({ name }) => name)).sort()]).toEqual([
			id,
			[...scenarios].sort(),
		]);
		for (const test of own) {
			const shown = bars(at(page(test.name)));
			const up = run.scenarios[test.name].direction === "up";
			expect([test.name, test.limits.map(({ ms }) => ms)]).toEqual([test.name, up ? callerLimits : [1000]]);
			for (const [adapter, { label, budgeted }] of Object.entries(run.adapters)) {
				seen.add(budgeted);
				const names = settings(run, adapter, test);
				expect([adapter, names.map(({ ms }) => ms)]).toEqual([adapter, up && budgeted ? callerLimits : [undefined]]);
				const wanted = names.map(({ name, ms }) => [name, `${label}${ms ? `, ${time(ms)} max latency` : ""}`]);
				const found = shown.filter((bar) => bar.adapter === adapter && names.some(({ name }) => name === bar.scenario));
				expect(found.map(({ scenario, title }) => [scenario, title])).toEqual(wanted);
			}
		}
	}
	expect(seen.size).toBe(2);
	// A page for one limit leads to the others, and says where the stacks without one are.
	const [test] = tests(run, run.groups.dropout.scenarios);
	for (const { name } of test.limits) {
		const source = at(page(name));
		for (const other of test.limits) expect(source).toContain(`href="${page(other.name)}"`);
		for (const { label, budgeted } of Object.values(run.adapters))
			expect([name, label, texts(source, ".fixed").join().includes(label)]).toEqual([
				name,
				label,
				!budgeted && name !== test.name,
			]);
	}
});

test("a max latency marks the bars it applies to, unless it is off the scale", () => {
	const marks = Object.keys(run.scenarios)
		.flatMap((name) => [...at(page(name)).matchAll(/<u style="right:([\d.]+)%"/g)])
		.map(([, right]) => Number(right));
	expect(marks.length).toBeGreaterThan(0);
	for (const right of marks) expect(right).toBeLessThanOrEqual(100);
	// Replies have no limit, so their charts have no mark and no column for it.
	for (const name of run.groups.reply.scenarios) {
		const chart = at(page(name)).split('aria-labelledby="price"')[1].split("</section>")[0];
		expect(chart).toContain("Reply lost");
		expect(chart).not.toContain("<u ");
		expect(chart).not.toContain("Max latency");
	}
});

test("the chart has every caller test, with one call per protocol and max latency", () => {
	const shown = spoken(run);
	expect(shown.map(({ group }) => group)).not.toContain("echo");
	for (const test of shown) {
		const source = home
			.split(`<div class="test test-${test.id}"`)[1]
			.split('<div class="test ')[0]
			.split("<section")[0];
		const wanted = takes(run, test);
		const rows = texts(source, ".row[data-protocol]:not(.said)");
		expect([test.name, rows.length]).toEqual([test.name, wanted.length]);
		const clips = [...source.matchAll(/data-clip="\/?([^"]*)"/g)].map(([, clip]) => clip);
		expect(clips).toEqual(wanted.map((take) => where(run, take)));
		for (const [i, take] of wanted.entries()) {
			const cell = run.cells[take.cell];
			if (cell.status !== "ok") throw new Error("drew a gap");
			const errors = cell.seeds[take.seed].metrics[WRONG];
			// The call that is heard got as many words wrong as the number beside it says.
			expect(cell.summary[WRONG]?.median).toBe(errors ?? undefined);
			const count = Math.round((errors ?? 0) * run.caller.words.length);
			expect(rows[i]).toContain(count ? `${count} word` : "every word");
			// So is everything else beside it, however late the other calls were.
			const one = alone(cell, take.seed);
			expect(rows[i]).toContain(readout(run, one, LATE).text);
			for (const { text } of shortfalls(run, one, WRONG)) expect(rows[i]).toContain(text);
			if (take.ms) expect(rows[i]).toContain(`${time(take.ms)} max`);
		}
	}
	// A stack with a max latency never shows at only one of them.
	const own = takes(run, tests(run, run.groups.dropout.scenarios)[0]).filter(
		({ adapter }) => run.adapters[adapter].budgeted,
	);
	expect(own.map(({ ms }) => ms)).toEqual(callerLimits);
});

test("every stack has an answer for every test at every max latency, and a face only for what was heard", () => {
	const all = columns(run);
	expect(texts(home, ".faces thead a")).toHaveLength(all.length);
	for (const { name } of all) expect(home).toContain(`<a href="${page(name)}"`);
	expect(all.flatMap(({ limits }) => limits.map(({ name }) => name)).sort()).toEqual(Object.keys(run.scenarios).sort());
	let marks = 0;
	for (const { adapter, scenario, cell, href } of measured) {
		const at = (rest: string) => texts(home, `.faces a[href="${href}"] ${rest}`);
		const echo = scenario === "aec";
		const up = run.scenarios[scenario].direction === "up";
		const own = `${echo ? "aec" : up ? "uplink" : "downlink"}.speech_coverage_pct`;
		const heard = severity(run, cell, own);
		// An echo that gets through is heard too, so hearing everything there earns no smile, and renders no empty SVG mark.
		const faces = [0, 1, 2, 3].filter((tone) => at(`.v-heard .face.f${tone}`).length);
		expect([adapter, scenario, faces]).toEqual([adapter, scenario, echo && heard === 0 ? [] : [heard as number]]);
		if (echo && heard === 0) expect(at(".v-heard svg")).toEqual([]);
		if (echo) expect(at(".v-words .mark")).toEqual([]);
		expect(at(".v-heard")[0]).toContain(readout(run, cell, own).text);

		// Wrong words and delay are drawn, not judged, and always say what never came.
		const wrong = echo ? "aec.double_talk_wer" : up ? WRONG : undefined;
		const late = echo ? undefined : up ? LATE : price(run, run.scenarios[scenario]).late;
		for (const [view, key] of [
			["words", wrong],
			["delay", late],
		] as const) {
			const answer = `.v-${view}`;
			if (!key) {
				expect([adapter, scenario, at(answer)[0]]).toEqual([adapter, scenario, "n/a"]);
				continue;
			}
			expect([adapter, scenario, view, at(`${answer} .face`).length > 0]).toEqual([
				adapter,
				scenario,
				view,
				!cell.summary[key],
			]);
			const short = shortfalls(run, cell, key);
			const said = at(`${answer} small`);
			if (up) expect(said).toEqual(expect.arrayContaining(short.map(({ text }) => text)));
			const worst = Math.max(0, ...short.map(({ tone }) => tone ?? 0));
			if (worst)
				expect([adapter, scenario, at(`${answer} small.f${worst}`).length > 0]).toEqual([adapter, scenario, true]);
		}
		if (echo && run.adapters[adapter].budgeted) {
			// The echo test ran at one limit, and says so wherever another one is chosen.
			const all = at(".v-heard");
			const ran = `at ${time(run.scenarios[scenario].budget_ms)}`;
			expect([adapter, all.length, all.filter((text) => text.includes(ran)).length]).toEqual([adapter, 3, 2]);
		}
		if (wrong !== WRONG) continue;
		const count = Math.round((cell.summary[WRONG]?.median ?? 0) * run.caller.words.length);
		const link = home.split(`<a href="${href}" data-tip`).at(-1) ?? "";
		const tallied =
			link
				.split("v-words")[1]
				.split("</svg>")[0]
				.match(/M[\d-]/g)?.length ?? 0;
		expect([adapter, scenario, tallied]).toEqual([adapter, scenario, Math.min(20, count)]);
		marks += tallied;
	}
	expect(marks).toBeGreaterThan(0);
	for (const { href, cell } of gaps) expect(texts(home, `.faces a[href="${href}"]`)).toContain(GAPS[cell.status]);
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
	const stacks = texts(at(page("aec")), "main .echo tbody tr");
	for (const { adapter, label, href } of echo) {
		const said = `${label} ${adapter.startsWith("moq-") ? "no canceller" : "Chromium AEC3"} `;
		expect([said, stacks.some((text) => text.startsWith(said))]).toEqual([said, true]);
		expect(texts(at(href), "main dd")).toContain("In the simulated room, where the microphone hears it too");
	}
});

test("gaps say what they are, everywhere", () => {
	expect(gaps.map(({ cell }) => cell.status).sort()).toEqual(["failed", "missing", "void"]);
	for (const { scenario, adapter, label, cell } of gaps) {
		const text = GAPS[cell.status];
		const drawn = bars(at(page(scenario))).find((bar) => bar.scenario === scenario && bar.adapter === adapter);
		if (drawn) expect(drawn.text).toEndWith(text);
		expect(texts(at(page(scenario)), ".numbers tr")).toContain(`${label} ${text} ${cell.reason}`);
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
		expect(cut.map((word) => word.toLowerCase())).toEqual(
			slips.flatMap((slip) => ("word" in slip ? [run.caller.words[slip.word]] : [])),
		);
		expect(added).toEqual(slips.flatMap((slip) => slip.heard ?? []));
		run.seeds.forEach((seed, i) => {
			const errors = cell.seeds[seed].errors;
			if (!errors.length) expect(found[i].toLowerCase()).toBe(plain(run.caller.words.join(" ")));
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

test("every bar plays what its listener received on the middle call", () => {
	let played = 0;
	for (const scenario of Object.keys(run.scenarios).filter((name) => name !== "aec")) {
		const source = at(page(scenario));
		// Each bar's button sits right before it and plays that same bar.
		const pairs = [...source.matchAll(/data-clip="\/?([^"]*)"(?:(?!<button|<a ).)*<a class="run" href="([^"]+)"/gs)];
		expect(pairs.length).toBe(bars(source).length - texts(source, "a.run.none").length);
		const down = run.scenarios[scenario].direction === "down";
		for (const [, clip, href] of pairs) {
			const [name, adapter] = href.split("/").slice(2);
			const path = cellOf(adapter, name);
			const cell = run.cells[path];
			if (cell.status !== "ok") throw new Error("a gap has nothing to play");
			const file = down ? "reply.wav" : "conversation.wav";
			const key = down ? "downlink.speech_coverage_pct" : WRONG;
			const [seed, ...rest] = clip.split(`/${path}/`)[1].split("/");
			expect([href, rest]).toEqual([href, [file]]);
			const scores = Object.values(cell.seeds).map((each) => each.metrics[key] ?? 0);
			expect([href, cell.seeds[seed].metrics[key]]).toEqual([
				href,
				scores.sort((a, b) => a - b)[Math.floor(scores.length / 2)],
			]);
			played++;
		}
	}
	expect(played).toBeGreaterThan(0);
});

test("the middle call breaks ties by the next metric, and a null sorts last", () => {
	const seeds = (...scores: [number, number | null][]) =>
		Object.fromEntries(
			scores.map(([wrong, late], i) => [i + 1, { metrics: { [WRONG]: wrong, [LATE]: late } }]),
		) as never;
	expect(middle(seeds([0.3, 1], [0.1, 2], [0.2, 3]), [WRONG, LATE])).toBe(3);
	expect(middle(seeds([0, 900], [0, 100], [0, 400]), [WRONG, LATE])).toBe(3);
	expect(middle(seeds([0, null], [0, 100], [0, 400]), [WRONG, LATE])).toBe(3);
	expect(middle(seeds([0, 7]), [WRONG, LATE])).toBe(1);
});

test("llms.txt links the chart of the longest reply dropout", async () => {
	const llms = await Bun.file(join(dist, "llms.txt")).text();
	expect(llms).toContain(`charts/${run.groups.reply.scenarios.at(-1)}.svg`);
	expect(llms).toContain("downlink.added_delay_ms");
});

test("what is not equal is said beside the numbers it touches", () => {
	const all = at("/voice/data/");
	const plain = (text: string) => text.replace(/[^\w ]/g, "");
	for (const note of run.notes) {
		expect(plain(texts(all, "main .notes li").join(" "))).toContain(plain(note.about));
		for (const [id, group] of Object.entries(run.groups)) {
			if (notes(run, id, shown(run, id)).includes(note))
				expect(plain(texts(home, "main .notes li").join(" "))).toContain(plain(note.about));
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
	const placed = run.tables.flatMap((table) => table.keys);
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

test("each seed's dropout is drawn where that seed had it", async () => {
	const kept = { document: globalThis.document, fetch: globalThis.fetch };
	const file = (body: string) =>
		Object.defineProperty(new Response(body), "url", { value: "https://bench.moq.dev/a/seed/log.jsonl" });
	// Another seed is checked by the time the files arrive, and the page must not be asked.
	const page = { querySelectorAll: () => [], querySelector: () => ({ value: "3" }) };
	Object.assign(globalThis, {
		document: page,
		fetch: async () => file(JSON.stringify({ agent: { tts_handoff_ms: [0, 20, 40] } })),
	});
	try {
		const { read } = await import("@/scripts/delay");
		const bands = Object.fromEntries(
			["1", "2", "3"].map((seed, i) => [seed, [{ from: i / 50, to: (i + 1) / 50, label: `seed ${seed}` }]]),
		);
		for (const reply of [false, true]) {
			const config = { seconds: 0.06, bands, reply };
			const found = await Promise.all(
				Object.keys(bands).map((seed) => read(file(ticks(1, 1, 1, 1, 1, 1)), config, seed)),
			);
			for (const [i, { describe }] of found.entries())
				expect([0, 2, 4].map((row) => describe(row)[2])).toEqual(
					[0, 1, 2].map((at) => (at === i ? `seed ${i + 1}` : undefined)) as string[],
				);
			await expect(read(file(ticks(1, 1, 1, 1, 1, 1)), config, "4")).rejects.toThrow("seed 4");
		}
	} finally {
		Object.assign(globalThis, kept);
	}
});

test("a test says the whole range of moments its seeds dropped at", () => {
	const scenario = structuredClone(run.scenarios["blackout-500-mid"]);
	expect(conditions(scenario)).toContain("100% loss from 2.5–2.85 s to 3–3.35 s");
	const moved = (by: number) => {
		const links = structuredClone(scenario.links);
		for (const { steps } of [links.up, links.down]) for (const step of steps) step.at_s += by;
		return links;
	};
	scenario.seed_links = { 1: moved(0), 2: moved(0.25), 3: moved(0.5) };
	expect(conditions(scenario)).toContain("100% loss from 2.5–3 s to 3–3.5 s");
	const value = rawVoice();
	value.scenarios["blackout-500-mid"] = scenario;
	acceptVoice(value);
	delete scenario.seed_links[2];
	expect(() => acceptVoice(value)).toThrow("every seed's links");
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
