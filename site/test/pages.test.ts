// Checks the built pages in dist/ against the run they were built from.

import { expect, test } from "bun:test";
import { existsSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { ref } from "@/lib/data";
import { GAPS, readout } from "@/lib/readout";
import { data, run, site } from "./fixture";

const dist = join(site, "dist");
const pages = readdirSync(dist, { recursive: true, encoding: "utf8" }).filter((path) => path.endsWith(".html"));
const html = new Map<string, string>(
	await Promise.all(
		pages.map(
			async (path) => [`/${path.replace(/index\.html$/, "")}`, await Bun.file(join(dist, path)).text()] as const,
		),
	),
);
const page = (path: string) => html.get(path) ?? "";

/** Collect the text of every element that matches, in document order. Matches must not nest. */
function texts(source: string, selector: string): string[] {
	const found: string[] = [];
	new HTMLRewriter()
		.on(selector, {
			element() {
				found.push("");
			},
			text(chunk) {
				found[found.length - 1] += chunk.text.replaceAll("&lt;", "<").replaceAll("&nbsp;", "\u00a0");
			},
		})
		.transform(source);
	return found.map((text) => text.replace(/[\n\t ]+/g, " ").trim());
}

const SCORES = ["video.vmaf.mean", "video.vmaf.p05", "audio.visqol_mos"];
const measured = Object.entries(run.cells).flatMap(([path, cell]) =>
	cell.status === "ok" ? [{ at: ref(path), cell }] : [],
);
const gaps = Object.entries(run.cells).flatMap(([path, cell]) =>
	cell.status === "ok" ? [] : [{ at: ref(path), cell }],
);
const suite = (name: string) => page(name === Object.keys(run.suites)[0] ? "/" : `/${name}/`);

test("the matrix shows VMAF and ViSQOL only beside coverage and freezes or silence", () => {
	for (const { at, cell } of measured) {
		for (const [view, key] of [
			["picture", "video.vmaf.mean"],
			["voice", "audio.visqol_mos"],
		]) {
			const [text] = texts(suite(at.suite), `a[href="${at.href}"] .v-${view}`);
			const found = readout(run, cell, key);
			expect(text).toStartWith(found.text);
			for (const pair of found.paired) expect(text).toContain(`${pair.text} ${pair.short}`);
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
				const want = [value.text, ...value.paired.map((pair) => `${pair.text} ${pair.short}`)];
				expect([at.path, key, cells.some((text) => want.every((part) => text.includes(part)))]).toEqual([
					at.path,
					key,
					true,
				]);
			}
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
		const bad = [...texts(source, "td:not(.track)"), ...texts(source, "th"), ...texts(source, ".v b")].filter(
			(text) => /NaN|undefined|null|Infinity/.test(text) || (!text && path !== "/data/"),
		);
		expect([path, bad]).toEqual([path, []]);
	}
});

test("every cell has a page and every link leads somewhere", () => {
	for (const path of Object.keys(run.cells)) expect(html.has(ref(path).href)).toBe(true);
	for (const [path, source] of html) {
		new HTMLRewriter()
			.on("a[href], link[href], script[src], video[src], details[data-src]", {
				element(found) {
					const to = found.getAttribute("href") ?? found.getAttribute("src") ?? found.getAttribute("data-src") ?? "";
					if (!to.startsWith("/")) return;
					const known = html.has(to) || existsSync(join(dist, to)) || existsSync(join(data, to));
					expect([path, to, known]).toEqual([path, to, true]);
				},
			})
			.transform(source);
	}
});

test("synthetic pages say so and stay out of search", () => {
	for (const [path, source] of html) {
		expect([
			path,
			source.includes("Synthetic data. Every number here is made up.") && source.includes("noindex, nofollow"),
		]).toEqual([path, true]);
	}
});
