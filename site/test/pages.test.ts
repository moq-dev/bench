// Checks the built pages in dist/ against the run they were built from.

import { expect, test } from "bun:test";
import { join } from "node:path";
import { ref } from "@/lib/data";
import { beside, GAPS, readout } from "@/lib/readout";
import { copies, ONCE } from "@/lib/views";
import { data, dead, read, run, runs, site, texts, voices } from "./fixture";

const dist = join(site, "dist");
const html = await read(dist);
const page = (path: string) => html.get(path) ?? "";

const SCORES = [
	"video.vmaf.mean",
	"video.vmaf.p05",
	"audio.visqol_mos",
	"audio.dnsmos_sig",
	"audio.dnsmos_bak",
	"audio.dnsmos_ovr",
];
const measured = Object.entries(run.cells).flatMap(([path, cell]) =>
	cell.status === "ok" ? [{ at: ref(path), cell }] : [],
);
const gaps = Object.entries(run.cells).flatMap(([path, cell]) =>
	cell.status === "ok" ? [] : [{ at: ref(path), cell }],
);
const suite = (name: string) => page(name === Object.keys(run.suites)[0] ? "/" : `/${name}/`);

test("both suites show neutral resource tables and the selected seed's role costs", () => {
	for (const data of [run, voices[0]]) {
		for (const served of [true, false]) {
			const [path, cell] =
				Object.entries(data.cells).find(
					([name, cell]) =>
						cell.status === "ok" && ["relay", "sfu"].includes(data.adapters[name.split("/")[0]].topology) === served,
				) ?? [];
			if (!path || cell?.status !== "ok") throw new Error("missing resource fixture");
			const [adapter, scenario] = path.split("/");
			const av = data.suite === "av";
			const href = av ? ref(path).href : `/voice/${scenario}/${adapter}/`;
			const index = av ? `/${scenario}/${ref(path).scenario}/` : `/voice/${scenario}/`;
			const table = texts(page(index), '.sheet[aria-label^="Resources,"]');
			const facts = texts(page(href), ".ran.s-1 dl div");
			const keys = Object.keys(data.metrics).filter((key) => key.startsWith("resources."));
			expect(keys).toHaveLength(6);
			for (const key of keys) {
				const metric = data.metrics[key];
				expect(metric.better).toBe("none");
				expect(metric.objective).toBeFalsy();
				const value = readout(data, cell, key);
				expect(table.some((text) => text.includes(metric.label) && text.includes(value.text))).toBeTrue();
				const shown = facts.find((fact) => fact.startsWith(metric.label));
				if (!served && key.startsWith("resources.server.")) expect(shown).toBeUndefined();
				else expect(shown).toContain(value.seeds[0]);
			}
		}
	}
});

test("the matrix shows VMAF and ViSQOL only beside coverage, freezes or silence, and VMAF beside its bitrate", () => {
	for (const { at, cell } of measured) {
		for (const [view, key] of [
			["picture", "video.vmaf.mean"],
			["voice", "audio.visqol_mos"],
		]) {
			const [text] = texts(suite(at.suite), `a[href="${at.href}"] .v-${view}`);
			const found = readout(run, cell, key);
			expect(text).toStartWith(found.text);
			for (const pair of found.paired) expect(text).toContain(beside(pair));
			if (view === "picture") for (const part of copies(cell, at.mode)) expect(text).toContain(part);
		}
	}
});

test("every other table does the same, for each seed", () => {
	const captions = (key: string) => (run.metrics[key].with ?? []).map((other) => run.metrics[other].short ?? "");
	for (const [path, source] of html) {
		if (path.split("/").length !== 6 && path.split("/").length !== 4) continue;
		// A cell page has one metric per row, and a scenario page one per column.
		const cellPage = path.split("/").length === 6;
		const found = cellPage ? texts(source, ".seeds tbody tr") : [];
		for (const key of SCORES) {
			const row = found.find((text) => text.startsWith(run.metrics[key].label));
			if (row) for (const short of captions(key)) expect(row.split(` ${short}`)).toHaveLength(2 + run.seeds.length + 1);
		}
	}
	for (const scenario of Object.keys(run.scenarios)) {
		const cells = texts(page(`/${scenario}/`), ".numbers td");
		for (const { at, cell } of measured.filter((each) => `${each.at.suite}/${each.at.scenario}` === scenario)) {
			for (const key of SCORES) {
				const value = readout(run, cell, key);
				const want = [value.text, ...value.paired.map((pair) => beside(pair))];
				expect([at.path, key, cells.some((text) => want.every((part) => text.includes(part)))]).toEqual([
					at.path,
					key,
					true,
				]);
			}
		}
	}
});

test("a stack that runs one way says why, wherever its other direction would be", () => {
	const both = Object.keys(run.cells).filter((path) => path.endsWith("/receiver"));
	const once = Object.keys(run.cells)
		.map(ref)
		.filter(({ path, mode }) => mode === "sender" && !both.includes(path.replace(/sender$/, "receiver")));
	for (const { suite: group, scenario, href } of once.filter((at) => at.scenario !== "clean")) {
		expect(texts(page(href), ".lede p").join()).toContain(ONCE);
		expect(texts(page(`/${group}/${scenario}/`), "section p").join()).toContain(ONCE);
		expect(texts(suite(group), "p.once").join()).toContain(ONCE);
	}
	expect(new Set(once.map(({ adapter }) => run.adapters[adapter].topology))).toEqual(
		new Set(["direct", "p2p", "relay", "sfu"]),
	);
	for (const { adapter, scenario } of once)
		if (["relay", "sfu"].includes(run.adapters[adapter].topology)) expect(scenario).toBe("clean");
});

test("every page with a picture score says once that each stack picks its own bitrate", () => {
	const said = "Each stack keeps the bitrates it ships";
	for (const [path, source] of html) {
		const scored = texts(source, ".v-picture, .numbers thead, .seeds tbody").some((text) => text.includes("VMAF"));
		// The data page has it among the rules for quoting a score.
		expect([path, source.split(said).length - 1]).toEqual([path, scored || path === "/data/" ? 1 : 0]);
	}
	expect(measured.some(({ at, cell }) => copies(cell, at.mode).length > 0)).toBe(true);
});

test("WebRTC evidence reports the observed CPU-limited percentage", () => {
	for (const { at } of measured) {
		const facts = texts(page(at.href), ".ran dl div").filter((text) => text.startsWith("CPU-limited encoding"));
		if (run.adapters[at.adapter].transport === "webrtc-udp") {
			expect(facts).toHaveLength(run.seeds.length);
			for (const fact of facts) expect(fact).toContain(at.scenario === "clean" ? "0%" : "1.3%");
		} else {
			expect(facts).toEqual([]);
		}
	}
});

test("gaps say what they are, everywhere", () => {
	expect(gaps.map(({ cell }) => cell.status).sort()).toEqual(["failed", "missing", "void"]);
	for (const { at, cell } of gaps) {
		expect(texts(suite(at.suite), `a[href="${at.href}"]`)).toEqual([GAPS[cell.status]]);
		expect(
			texts(page(`/${at.suite}/${at.scenario}/`), "td.gap").some(
				(text) => text.includes(GAPS[cell.status]) && text.includes(cell.reason),
			),
		).toBe(true);
		const [said] = texts(page(at.href), "main .gap");
		expect(said).toStartWith(GAPS[cell.status]);
		expect(said).toEndWith(cell.reason);
	}
});

test("no page shows a blank, a NaN or an undefined value", () => {
	for (const [path, source] of html) {
		// Only the glossary has a column that may be empty.
		const glossary = path.endsWith("/data/");
		const bad = [
			...texts(source, "td:not(.track)"),
			...texts(source, "th"),
			...texts(source, ".v b"),
			...(glossary ? [] : texts(source, "dd")),
		].filter((text) => /NaN|undefined|null|Infinity/.test(text) || (!text && !glossary));
		expect([path, bad]).toEqual([path, []]);
	}
});

test("every cell has a page and every link leads somewhere", () => {
	for (const path of Object.keys(run.cells)) expect(html.has(ref(path).href)).toBe(true);
	expect(dead(html, dist, data).slice(0, 20)).toEqual([]);
});

test("objective completeness views are shaded, subjective views are neutral, and trade-offs + notes render", () => {
	for (const group of Object.keys(run.suites)) {
		const source = suite(group);
		expect(source).toContain('class="v v-frames h');
		expect(source).toContain('class="v v-sound h');
		for (const view of ["freeze", "video-delay", "picture", "voice", "audio-delay", "sync", "startup"]) {
			expect(source).toContain(`class="v v-${view} neutral"`);
			expect(source).not.toContain(`class="v v-${view} h`);
		}
	}
	for (const scenario of Object.keys(run.scenarios)) {
		const source = page(`/${scenario}/`);
		expect(source).toContain('class="av-tradeoff"');
		expect(source).toContain("Video delay vs. frozen picture");
		expect(source).toContain("Bitrate used vs. VMAF");
	}
	const dataPage = page("/data/");
	for (const note of run.notes ?? []) {
		expect(dataPage).toContain(note.about);
	}
	expect(texts(suite("workloads"), "span.unsupported").length).toBeGreaterThan(0);
});

test("a suite with more than one run links to its trends", () => {
	expect(Math.min(runs.length, voices.length)).toBeGreaterThan(1);
	expect(texts(page("/"), ".tabs a")).toContain("Trends");
	expect(page("/")).toContain('href="/trends/"');
	expect(page("/voice/")).toContain('href="/voice/trends/"');
});

test("synthetic pages say so and stay out of search", () => {
	for (const [path, source] of html) {
		expect([
			path,
			source.includes("Synthetic data. Every number here is made up.") && source.includes("noindex, nofollow"),
		]).toEqual([path, true]);
	}
});
