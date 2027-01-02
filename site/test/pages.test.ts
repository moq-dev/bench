// Checks the built pages in dist/ against the run they were built from.

import { expect, test } from "bun:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ref } from "@/lib/data";
import { alone } from "@/lib/evidence";
import { beside, format, GAPS, readout } from "@/lib/readout";
import { severity, shortfalls } from "@/lib/severity";
import { call, measured as where } from "@/lib/video";
import { copies, ONCE } from "@/lib/views";
import { build, data, dead, folder, rawVoice, read, run, runs, site, texts, voice, voices } from "./fixture";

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
const home = page("/video/");

test("both suites show neutral resource tables and the selected seed's role costs", () => {
	for (const data of [run, voices[0]]) {
		for (const served of [true, false]) {
			const [path, cell] =
				Object.entries(data.cells).find(
					([name, cell]) =>
						cell.status === "ok" &&
						["relay", "sfu", "playback-relay"].includes(data.adapters[name.split("/")[0]].topology) === served,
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

test("every answer on the Video page says its number, what that leaves out, and everything else in its tooltip", () => {
	const views = {
		freeze: "video.freeze_pct",
		delay: "video.latency_ms.p95",
		picture: "video.vmaf.mean",
		sound: "audio.audio_coverage_pct",
	};
	const tips = new Map(
		[...home.matchAll(/<a href="([^"]+)" data-tip="[^"]*" data-lines="([^"]*)"/g)].map(([, href, lines]) => [
			href,
			texts(`<p>${lines}</p>`, "p")[0],
		]),
	);
	for (const { at, cell } of measured) {
		for (const [view, key] of Object.entries(views)) {
			const link = `.faces a[href="${at.href}"] .v-${view}`;
			const [text] = texts(home, link);
			expect(text).toStartWith(readout(run, cell, key).text);
			for (const { text: short, tone } of shortfalls(run, cell, key))
				expect(texts(home, `${link} small.f${tone}`)).toContain(short);
			// Delay and sharpness are drawn, not judged.
			const tone = severity(run, cell, key);
			expect([
				at.path,
				view,
				texts(home, `${link} ${tone === undefined ? ".mark" : `.face.f${tone}`}`).length > 0,
			]).toEqual([at.path, view, true]);
			expect([at.path, view, texts(home, `${link} .face`).length > 0]).toEqual([at.path, view, tone !== undefined]);
			for (const value of [readout(run, cell, key), ...readout(run, cell, key).paired])
				expect([at.path, tips.get(at.href)]).toEqual([
					at.path,
					expect.stringContaining(texts(`<p>${value.label}: ${value.text}</p>`, "p")[0]),
				]);
		}
		for (const part of copies(cell, at.mode)) expect(tips.get(at.href)).toContain(part);
	}
	// Every stack is on every network, whichever link is bad, and none is called the best.
	const networks = Object.keys(run.scenarios);
	for (const way of ["sender", "receiver"]) {
		const all = texts(home, ".faces tbody tr").length;
		const other = texts(home, `.faces tbody tr.way-${way === "sender" ? "receiver" : "sender"}`).length;
		expect([way, all - other]).toEqual([way, Object.keys(run.adapters).length]);
	}
	expect(texts(home, ".faces thead a")).toEqual(networks.map((name) => run.scenarios[name].label));
	expect(home).not.toMatch(/winner|best stack/i);
});

test("the chart on the Video page has every stack on every network, each with its numbers", () => {
	for (const name of Object.keys(run.scenarios)) {
		for (const way of ["sender", "receiver"]) {
			const rows = texts(home, `.net-${name.replace("/", "-")} .way-${way} .row`);
			expect([name, way, rows.length]).toEqual([name, way, Object.keys(run.adapters).length]);
			for (const { at, cell } of measured.filter(
				({ at }) => `${at.suite}/${at.scenario}` === name && at.mode === way,
			)) {
				// The numbers belong to the call that is drawn.
				const one = alone(cell, call(at.path, cell).seed);
				const said = ["video.freeze_pct", "video.latency_ms.p95", "video.frames_received_pct"].map(
					(key) => readout(run, one, key).text,
				);
				expect([at.path, rows.some((row) => said.every((text) => row.includes(text)))]).toEqual([at.path, true]);
			}
		}
	}
});

test("each line plays the very call that it draws, and no picture shows before that", () => {
	for (const name of Object.keys(run.scenarios))
		for (const way of ["sender", "receiver"] as const) {
			const part = home
				.split(`<div class="net net-${name.replace("/", "-")}"`)[1]
				.split('<div class="net ')[0]
				.split(`<div class="way-${way}"`)[1]
				.split('<div class="way-')[0]
				.split('<div class="player"')[0];
			const drawn = Object.keys(run.adapters).flatMap((adapter) => {
				const at = where(run, adapter, name, way);
				const cell = at && run.cells[at.path];
				return at && cell?.status === "ok" ? [`${run.base}${at.path}/${call(at.path, cell).seed}/comparison.mp4`] : [];
			});
			const plays = [...part.matchAll(/data-video="([^"]*)"/g)].map(([, video]) => video);
			expect([name, way, plays.sort()]).toEqual([name, way, drawn.sort()]);
		}
	const videos = [...home.matchAll(/<video[^>]*>/g)].map(([tag]) => tag);
	expect(videos).toHaveLength(1);
	expect(videos[0]).toContain("controls");
	expect(videos[0]).toContain('preload="none"');
	expect(videos[0]).not.toMatch(/src=|poster=/);
	// Distinct legends for impaired end vs network, and gap tooltips carry both title and reason.
	expect(texts(home, "fieldset legend")).toContain("Impaired end");
	expect(home).toMatch(/class="none" data-tip="[^"]+" data-reason="[^"]+"/);
	// Its picture needs its credit, which the synthetic one does not have.
	expect(texts(home, ".player")).toHaveLength(1);
});

test("the front page leads to both kinds of call, and nowhere else", () => {
	const links = [...page("/").matchAll(/<a [^>]*href="([^"]*)"/g)].map(([, href]) => href);
	expect(links.filter((href) => !href.startsWith("https:")).sort()).toEqual(["#main", "/", "/video/", "/voice/"]);
	expect(texts(page("/"), "h1")).toEqual(["MoQ Benchmarks"]);
});

test("only dynamic media links show recovery on the cell and scenario pages", () => {
	for (const { at, cell } of measured) {
		const path = `${at.suite}/${at.scenario}`;
		const dynamic = Object.values(run.scenarios[path].links.sender).some(
			({ steps, cross_traffic }) => steps.length > 0 || cross_traffic !== null,
		);
		for (const key of ["video.recovery.time_to_720p_ms", "video.recovery.time_to_latency_ms"]) {
			expect(key in cell.summary).toBe(dynamic);
			for (const source of [page(at.href), page(`/${path}/`)]) {
				expect(source.includes(run.metrics[key].label)).toBe(dynamic);
				expect(source).toContain("Video delay, 99th percentile");
			}
			if (dynamic && cell.summary[key] === null) expect(readout(run, cell, key).text).toContain("not observed");
		}
		expect(page(at.href)).toContain("wire_series.jsonl");
	}
});

test("staged Epoch 2 keeps playback arms receiver-only and renders tcp-bloat", async () => {
	const root = mkdtempSync(join(tmpdir(), "bench-site-epoch-2-"));
	try {
		const generated = Bun.spawnSync(["python3", "-m", "publish", "synthetic", root], {
			cwd: join(site, ".."),
			env: { ...process.env, BENCH_AV_EPOCH: "2" },
		});
		expect(generated.exitCode).toBe(0);
		const built = await build({ BENCH_DATA: root, BENCH_AV_EPOCH: "2" });
		expect([built.code, built.text, built.broken]).toEqual([0, "", []]);
		const matrix = built.html.get("/video/") ?? "";
		expect(matrix).toContain("MoQ JS QMux WebSocket");
		expect(matrix).toContain('href="/bufferbloat/tcp-bloat/receiver/moq-js-ws/"');
		// A stack that only plays has no upload to go bad, so its other row stays empty.
		const only = (way: string) => texts(matrix, `.faces tr.way-${way} [title="This stack only plays"]`).length;
		expect(only("receiver")).toBe(0);
		expect(only("sender")).toBeGreaterThan(0);
		expect(built.html.get("/bufferbloat/tcp-bloat/receiver/moq-js-ws/") ?? "").not.toContain(ONCE);
		expect(built.html.get("/bufferbloat/tcp-bloat/") ?? "").toContain("TCP bloat");
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
}, 60_000);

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
	}
	expect(texts(home, ".notes").join()).toContain(ONCE);
	expect(new Set(once.map(({ adapter }) => run.adapters[adapter].topology))).toEqual(
		new Set(["direct", "p2p", "relay", "sfu"]),
	);
	for (const { adapter, scenario } of once)
		if (["relay", "sfu"].includes(run.adapters[adapter].topology)) expect(scenario).toBe("clean");
});

test("every page with a picture score says once that each stack picks its own bitrate", () => {
	const said = "Each stack keeps the bitrates it ships";
	for (const [path, source] of html) {
		const scored =
			path === "/video/" || texts(source, ".numbers thead, .seeds tbody").some((text) => text.includes("VMAF"));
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
		expect(texts(home, `.faces a[href="${at.href}"]`)).toContain(GAPS[cell.status]);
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
		].filter(
			(text) =>
				(/NaN|undefined|null|Infinity/.test(text) && !text.includes("recovery slower than about 9 seconds")) ||
				(!text && !glossary),
		);
		expect([path, bad]).toEqual([path, []]);
	}
});

test("every cell has a page and every link leads somewhere", () => {
	for (const path of Object.keys(run.cells)) expect(html.has(ref(path).href)).toBe(true);
	expect(dead(html, dist, data).slice(0, 20)).toEqual([]);
});

test("trade-offs and notes render", () => {
	for (const scenario of Object.keys(run.scenarios)) {
		const source = page(`/${scenario}/`);
		expect(source).toContain('class="av-tradeoff"');
		expect(source).toContain("Video delay vs. frozen picture");
		expect(source).toContain("Delivered bitrate vs. VMAF");
	}
	const dataPage = page("/data/");
	for (const note of run.notes ?? []) {
		expect(dataPage).toContain(note.about);
	}
	expect(run.suites.workloads).toBeUndefined();
});

test("a suite with more than one run links to its trends", () => {
	expect(Math.min(runs.length, voices.length)).toBeGreaterThan(1);
	expect(home).toContain('href="/trends/"');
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

test("every A/V scenario has exactly one neutral comparator with two pickers and two clips", () => {
	const expected = Object.keys(run.scenarios)
		.map((key) => `/${key}/compare/`)
		.sort();
	expect([...html.keys()].filter((path) => path.endsWith("/compare/")).sort()).toEqual(expected);
	for (const path of expected) {
		const source = page(path);
		expect(page(path.replace("compare/", ""))).toContain(`href="${path}"`);
		expect(texts(source, "video")).toHaveLength(2);
		expect(texts(source, "select[name=a] option")).toEqual(texts(source, "select[name=b] option"));
		expect(texts(source, "select[name=seed] option")).toEqual(run.seeds.map(String));
		expect(source).toContain("data-comparator");
		expect(source).not.toMatch(/winner|best stack/i);
	}
	for (const { at } of measured)
		expect(page(at.href)).toContain(`/${at.suite}/${at.scenario}/compare/?a=${at.adapter}&amp;mode=${at.mode}`);
});

test("scenario and Method & data cards contain observations for the right media", () => {
	for (const path of ["/livetok-parity/bw-drop/", "/data/"]) {
		const source = page(path);
		const cards = texts(source, ".method-card");
		expect(cards.length).toBeGreaterThan(1);
		const labels = texts(source, ".method-card h3");
		expect(labels).toEqual([...labels].sort((a, b) => a.localeCompare(b, "en", { sensitivity: "base" })));
		const facts = cards.join(" ");
		for (const field of [
			"Video encoder / decoder synthetic encoder / synthetic decoder",
			"H.264 profile 42c01f",
			"Audio target 32000 bps",
			"1280×720",
			"Simulcast layers",
			"Ladder renditions",
			"CPU-limited encoding",
			"Propagation delay 0 ms",
		])
			expect(facts).toContain(field);
	}
	for (const path of ["/voice/clean/", "/voice/data/"]) {
		const [card] = texts(page(path), '.method-card[data-adapter="ws-opus"]');
		expect(card).toContain("Audio encoder / decoder");
		expect(card).toContain("Audio codec opus · 32000 bps");
		expect(card).toContain("Opus mode voip");
		expect(card).not.toContain("Video encoder");
	}
	expect(texts(page("/voice/clean/ws-opus/"), ".method-card")).toEqual([]);
});

test("all cells have rerun commands and only measured cells link evidence", () => {
	for (const { at, cell } of [...measured, ...gaps]) {
		const source = page(at.href);
		expect(texts(source, ".receipt .command")).toEqual(
			run.seeds.map(
				(seed) =>
					`nix develop --command python3 -m runner .tmp/reproduce/${at.path}/${seed} --adapter ${at.adapter} --suite ${at.suite} --scenario ${at.scenario} --mode ${at.mode} --seed ${seed}`,
			),
		);
		expect(texts(source, ".receipt")[0]).toContain(run.commit);
		expect(texts(source, ".receipt dt")).toEqual(cell.status === "ok" ? run.seeds.map(() => "Profile SHA-256") : []);
	}
	for (const [path, cell] of Object.entries(voice.cells)) {
		const [adapter, scenario] = path.split("/");
		const source = page(`/voice/${scenario}/${adapter}/`);
		expect(texts(source, ".receipt .command")).toEqual(
			voice.seeds.map(
				(seed) =>
					`nix develop --command python3 -m runner.voice .tmp/reproduce/${path}/${seed} --adapter ${adapter} --profile ${scenario} --seed ${seed}`,
			),
		);
		expect(texts(source, ".receipt")[0]).toContain(voice.commit);
		if (cell.status === "ok") expect(texts(source, ".receipt dt")).toContain("Corpus manifest SHA-256");
		else expect(texts(source, ".receipt dt")).toEqual([]);
	}
});

test("A/V panels keep every seed, annotate frame loss on VMAF and list outages with coverage and freezes", () => {
	let labels = 0;
	let outages = 0;
	for (const { at, cell } of measured) {
		const source = page(`/${at.suite}/${at.scenario}/`);
		const link = `.av-tradeoff svg a[href="${at.href}"]`;
		const frames = readout(run, cell, "video.frames_received_pct");
		const frozen = readout(run, cell, "video.freeze_pct");
		const quality = readout(run, cell, "video.vmaf.mean");
		if (quality.seeds.every((value) => value === "none")) {
			expect(texts(source, `${link}.outage`)).toEqual(Array(2).fill(run.adapters[at.adapter].label));
			expect(texts(source, ".av-tradeoff svg text")).toContain("Partial outage");
			expect(source).toContain(`${beside(frames)}, ${beside(frozen)}`);
			outages++;
		} else {
			expect(texts(source, `${link} circle.dot`)).toHaveLength(2);
			expect(texts(source, `${link} circle.seed`)).toHaveLength(2 * (run.seeds.length - 1));
			const low = frames.spread?.min;
			const coverage = texts(
				source,
				`.av-tradeoff svg[aria-label^="Delivered bitrate vs. VMAF"] a[href="${at.href}"] text.coverage`,
			);
			if (low != null && low < 100) {
				expect(coverage).toEqual([format(low, run.metrics[frames.key])]);
				labels++;
			} else expect(coverage).toEqual([]);
		}
	}
	expect(Math.min(labels, outages)).toBeGreaterThan(0);
});

test("an ending that one seed lost is not drawn as a delay", async () => {
	const value = rawVoice();
	const name = value.groups.dropout.scenarios[0];
	const cell = value.cells[`moq-native-direct/${name}/sender`];
	if (cell.status !== "ok") throw new Error("expected a measured dropout");
	const late = "uplink.end_of_turn_ms";
	cell.summary[late] = null;
	cell.seeds[1].metrics[late] = null;
	cell.seeds[1].metrics["uplink.trailing_lost_ms"] = 321;
	const wrong = readout(value, cell, "uplink.wer");
	const { code, text, html } = await build({ BENCH_DATA: folder({ voice: value }) });
	expect([code, text]).toEqual([0, ""]);
	const bar = `a.run[href="/voice/${name}/moq-native-direct/"]`;
	const source = html.get(`/voice/${name}/`) ?? "";
	const [said, ...more] = texts(source, bar);
	expect(more).toEqual([]);
	expect(said).toContain("1 of 3 lost");
	expect(said).toContain(wrong.text);
	expect(texts(source, `${bar} .late i.never`)).toHaveLength(1);
}, 30_000);
