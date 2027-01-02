import { beforeAll, expect, test } from "bun:test";
import { EPOCHS as AV_EPOCHS, STAGED as AV_STAGED } from "@/lib/av/registry";
import { clip } from "@/lib/clip";
import { KNOWN } from "@/lib/data";
import { readout } from "@/lib/readout";
import { EPOCHS, STAGED } from "@/lib/voice/registry";
import { accept, acceptVoice, build, data, folder, raw, rawVoice, retained, texts, voice, whole } from "./fixture";

test("the site knows the epochs and schemas emitted by both graders", () => {
	for (const run of [raw(), rawVoice()]) {
		expect(KNOWN[run.suite][run.epoch]).toBe(run.schema_version);
	}
});

test("the staged A/V schema is readable only when selected", () => {
	if (AV_STAGED === undefined) return;
	const staged = {
		...raw(),
		epoch: AV_STAGED,
		schema_version: AV_EPOCHS[AV_STAGED],
		kind: "preview" as const,
		clip: "tears-of-steel",
	};
	const held = process.env.BENCH_AV_EPOCH;
	try {
		delete process.env.BENCH_AV_EPOCH;
		expect(() => accept(staged)).toThrow("is staged");
		process.env.BENCH_AV_EPOCH = String(AV_STAGED);
		expect(accept(staged).epoch).toBe(AV_STAGED);
		expect(() => accept({ ...staged, kind: "published" })).toThrow("is staged");
	} finally {
		if (held === undefined) delete process.env.BENCH_AV_EPOCH;
		else process.env.BENCH_AV_EPOCH = held;
	}
});

test("reads a run it knows", () => {
	expect(accept(raw()).base).toBe("/runs/1/x/");
});

test("credits the film each run plays", () => {
	expect(clip(accept(raw())).title).toBe("Sintel");
	expect(clip({ run_id: "x", clip: "tears-of-steel" }).title).toBe("Tears of Steel");
	expect(() => clip({ run_id: "x", clip: "home-video" })).toThrow("x: unknown clip home-video");
	expect(() => accept({ ...raw(), clip: "home-video" })).toThrow("unknown clip home-video");
	const held = process.env.BENCH_AV_EPOCH;
	process.env.BENCH_AV_EPOCH = "2";
	try {
		expect(() => accept({ ...raw(), epoch: 2, schema_version: AV_EPOCHS[2] })).toThrow("missing clip");
		expect(accept({ ...raw(), epoch: 2, schema_version: AV_EPOCHS[2], clip: "tears-of-steel" }).clip).toBe(
			"tears-of-steel",
		);
	} finally {
		if (held === undefined) delete process.env.BENCH_AV_EPOCH;
		else process.env.BENCH_AV_EPOCH = held;
	}
});

test("refuses formats, epochs, schemas and kinds it does not know", () => {
	expect(() => accept({ ...raw(), format: 2 })).toThrow("unknown format");
	expect(() => accept({ ...raw(), epoch: 2 })).toThrow("unknown epoch 2");
	const next = raw().schema_version + 1;
	expect(() => accept({ ...raw(), schema_version: next })).toThrow(`schema version ${next}`);
	expect(() => accept({ ...raw(), kind: "draft" })).toThrow("unknown kind");
});

test("never mixes up the suites, whose schemas share numbers", () => {
	expect(acceptVoice(rawVoice()).base).toBe("/runs/voice-epoch-1/x/");
	expect(() => accept(rawVoice())).toThrow("unknown format 1 for voice");
	expect(() => acceptVoice(raw())).toThrow("unknown format 1 for av");
	expect(() => acceptVoice({ ...rawVoice(), schema_version: 5 })).toThrow("schema version 5");
	expect(() => acceptVoice({ ...rawVoice(), schema_version: 18 })).toThrow("schema version 18");
	expect(() => accept({ ...raw(), schema_version: 13 })).toThrow("schema version 13");
	expect(() => accept({ ...raw(), schema_version: 12 })).toThrow("schema version 12");
});

test("validates bounded host-contention provenance", () => {
	const rerun = {
		cell: "stack/clean/sender",
		seed: 1,
		attempt: 1,
		reason: "contended host",
		timestamp_utc: "2026-12-27T18:00:00Z",
	};
	const av = accept({ ...raw(), contention_reruns: [rerun] });
	expect(av.contention_reruns).toEqual([rerun]);
	for (const bad of [
		{ ...rerun, reason: "" },
		{ ...rerun, attempt: 3 },
		{ ...rerun, timestamp_utc: "tomorrow" },
	]) {
		expect(() => accept({ ...raw(), contention_reruns: [bad] })).toThrow("malformed contention_reruns");
	}
	expect(() => accept({ ...raw(), contention_reruns: [rerun, rerun, rerun] })).toThrow("too many contention_reruns");
});

test("requires the new rate and two-way blackout only in the new schemas", () => {
	const av = raw();
	expect(av.schema_version).toBe(14);
	av.metrics["video.vmaf.mean"].with = ["video.frames_received_pct", "video.freeze_pct", "link.bitrate_bps"];
	expect(() => accept(av)).toThrow("needs link.offered_bitrate_bps");
	const call = rawVoice();
	expect(call.schema_version).toBe(23);
	call.scenarios["blackout-1500-mid"].links.down.steps = [];
	expect(() => acceptVoice(call)).toThrow("both directions");
});

test("shows a staged Voice epoch only while it is selected, and never as published", () => {
	if (STAGED === undefined) return;
	const staged = { ...whole(rawVoice()), epoch: STAGED, schema_version: EPOCHS[STAGED] };
	const held = process.env.BENCH_VOICE_EPOCH;
	try {
		delete process.env.BENCH_VOICE_EPOCH;
		expect(() => acceptVoice({ ...staged, kind: "preview" })).toThrow("is staged");
		process.env.BENCH_VOICE_EPOCH = String(STAGED);
		expect(acceptVoice({ ...staged, kind: "preview" }).epoch).toBe(STAGED);
		expect(() => acceptVoice({ ...staged, kind: "published" })).toThrow("is staged");
	} finally {
		if (held === undefined) delete process.env.BENCH_VOICE_EPOCH;
		else process.env.BENCH_VOICE_EPOCH = held;
	}
});

test("refuses a published run with a gap", () => {
	expect(() => accept({ ...raw(), kind: "published" })).toThrow("in a published run");
	expect(() => acceptVoice({ ...rawVoice(), kind: "published" })).toThrow("in a published run");
});

test("refuses a cell without a metric, a reason, or a score's required pair", () => {
	const bare = raw();
	const [name, cell] = Object.entries(bare.cells).find(([, found]) => found.status === "ok") ?? [];
	if (!name || cell?.status !== "ok") throw new Error("no measured cell");
	delete cell.summary["video.freeze_pct"];
	expect(() => accept(bare)).toThrow(`${name} has no video.freeze_pct`);

	const silent = raw();
	silent.cells[name] = { status: "void", reason: "" };
	expect(() => accept(silent)).toThrow("unknown state");

	const alone = raw();
	delete alone.metrics["video.freeze_pct"];
	expect(() => accept(alone)).toThrow("needs the missing metric video.freeze_pct");
});

test("refuses a Voice cell without what its own test scores", () => {
	const name = Object.keys(voice.cells).find((each) => each.includes("/aec/")) ?? "";
	const echo = rawVoice();
	const cell = echo.cells[name];
	if (cell?.status !== "ok") throw new Error("no measured echo cell");
	// Echo cells have no reply delay, and that is fine.
	expect(cell.summary["downlink.ttfa_ms"]).toBeUndefined();
	delete cell.summary["aec.double_talk_wer"];
	expect(() => acceptVoice(echo)).toThrow(`${name} has no aec.double_talk_wer`);
});

test("a Voice run without its own tables gets those of its schema", () => {
	const { tables: carried, ...bare } = rawVoice();
	expect(acceptVoice(bare).tables).toEqual(carried);
	for (const epoch of [1, 3]) {
		const old = retained(epoch);
		expect([old.epoch, "tables" in old]).toEqual([epoch, false]);
		const { tables, metrics } = acceptVoice(old);
		expect(tables.map((table) => table.label)).toEqual(carried.map((table) => table.label));
		// Epoch 3 added the last-speech timestamp, and Epoch 4 added reply delay.
		const missing = [
			...(epoch < 3 ? ["uplink.speech_arrived_ms"] : []),
			...(epoch < 4 ? ["downlink.added_delay_ms"] : []),
		];
		const keys = carried.flatMap((table) => table.keys).filter((key) => !missing.includes(key));
		expect(tables.flatMap((table) => table.keys)).toEqual(keys);
		expect(Object.keys(metrics).sort()).toEqual(keys.sort());
	}
});

test("refuses tables that leave out a metric, repeat one or name one the run lacks", () => {
	for (const change of [
		(keys: string[]) => keys.slice(1),
		(keys: string[]) => [...keys, keys[0]],
		(keys: string[]) => [...keys, "uplink.unknown"],
	]) {
		const call = rawVoice();
		call.tables[0].keys = change(call.tables[0].keys);
		expect(() => acceptVoice(call)).toThrow("do not hold every metric once");
	}
});

test("builds retained Voice runs, and shows a metric that only the run names", async () => {
	const grown = rawVoice();
	const key = "uplink.made_up_ms";
	grown.metrics[key] = { label: "Made up delay", unit: "ms", better: "lower", about: "Only in this test." };
	grown.tables[0].keys.push(key);
	for (const scenario of Object.values(grown.scenarios)) scenario.metrics.push(key);
	for (const cell of Object.values(grown.cells)) {
		if (cell.status !== "ok") continue;
		for (const seed of Object.values(cell.seeds)) seed.metrics[key] = 1234;
		cell.summary[key] = { median: 1234, iqr: 0, min: 1234, max: 1234 };
	}
	const built = await Promise.all(
		[retained(1), retained(3), grown].map((voice) => build({ BENCH_DATA: folder({ voice }) })),
	);
	for (const { code, text, broken } of built) expect([code, text, broken]).toEqual([0, "", []]);
	const pages = ["/voice/data/", "/voice/trends/", "/voice/clean/", "/voice/clean/ws-opus/"];
	const shows = (label: string) =>
		built.map(({ html }) => pages.map((page) => (html.get(page) ?? "").includes(label)).join());
	const [all, none] = [true, false].map((each) => pages.map(() => each).join());
	expect(shows("Last speech arrives late")).toEqual([none, all, all]);
	expect(shows("Made up delay")).toEqual([none, none, all]);
}, 60_000);

test("builds a preview without reply tests, and explains a max latency drawn at the very end of its scale", async () => {
	const legend = "The max latency we set";
	const [reaches, beyond] = await Promise.all(
		[150, 100].map((late) => {
			const voice = retained(3);
			for (const name of voice.groups.reply.scenarios) {
				delete voice.scenarios[name];
				for (const path of Object.keys(voice.cells)) if (path.split("/")[1] === name) delete voice.cells[path];
			}
			delete (voice.groups as Partial<typeof voice.groups>).reply;
			// The scale ends at the slowest median, and the lowest max latency here is 150 ms.
			for (const cell of Object.values(voice.cells)) {
				if (cell.status !== "ok" || !cell.summary["uplink.end_of_turn_ms"]) continue;
				cell.summary["uplink.end_of_turn_ms"] = { median: late, iqr: 0, min: late, max: late };
			}
			return build({ BENCH_DATA: folder({ voice }) });
		}),
	);
	for (const { code, text, broken } of [reaches, beyond]) expect([code, text, broken]).toEqual([0, "", []]);
	const chart = (built: typeof reaches) => built.html.get("/voice/blackout-1500-mid/") ?? "";
	expect(chart(reaches)).toContain(legend);
	expect(chart(beyond)).toContain("Turn ends late");
	expect(chart(beyond)).not.toContain(legend);
	expect(texts(reaches.html.get("/voice/") ?? "", ".groups").join()).not.toContain("reply");
}, 60_000);

test("a reply dropout shows its start or its added delay by place, and older epochs keep theirs", async () => {
	const voice = rawVoice();
	const [start, mid, longStart, longMid] = voice.groups.reply.scenarios;
	// Give the added delay a distinctive value and lose one whole reply.
	const key = "downlink.added_delay_ms";
	for (const [name, cell] of Object.entries(voice.cells)) {
		if (cell.status !== "ok" || !voice.groups.reply.scenarios.includes(name.split("/")[1])) continue;
		const lost = name === `ws-opus/${start}/sender`;
		for (const seed of Object.values(cell.seeds)) {
			seed.metrics[key] = lost ? null : 4321;
			if (lost) seed.metrics["downlink.ttfa_ms"] = null;
		}
		cell.summary[key] = lost ? null : { median: 4321, iqr: 0, min: 4321, max: 4321 };
		if (lost) cell.summary["downlink.ttfa_ms"] = null;
	}
	const older = retained(3);
	const [now, before] = await Promise.all([
		build({ BENCH_DATA: folder({ voice }) }),
		build({ BENCH_DATA: folder({ voice: older }) }),
	]);
	for (const { code, text, broken } of [now, before]) expect([code, text, broken]).toEqual([0, "", []]);
	expect(now.llms).toContain(`charts/${longStart}.svg`);
	expect(now.llms).toContain(`charts/${longMid}.svg`);
	expect(before.llms).toContain("charts/tts-blackout-2000.svg");
	expect(before.llms).not.toContain("charts/tts-blackout-500.svg");
	// The overview uses time to first audio at the start, added delay in the middle and p95 on Epoch 3.
	const delay = (built: typeof now, run: typeof voice, scenario: string, metric: string) => {
		const cell = run.cells[`moq-js-direct/${scenario}/sender`];
		if (cell.status !== "ok") throw new Error("missing reply");
		const href = `/voice/${scenario}/moq-js-direct/`;
		const values = texts(built.html.get("/voice/") ?? "", `.faces a[href="${href}"] .v-delay b`);
		expect(values).toEqual(Array(3).fill(readout(run, cell, metric).text));
	};
	delay(before, older, "tts-blackout-2000", "downlink.latency_ms.p95");
	const reply = (built: typeof now, scenario: string) =>
		(built.html.get(`/voice/${scenario}/`) ?? "").split('aria-labelledby="price"')[1].split("</section>")[0];
	const bar = (scenario: string, adapter: string) => {
		const source = reply(now, scenario)
			.split(`<a class="run" href="/voice/${scenario}/${adapter}/"`)[1]
			.split("</a>")[0];
		const [at] = texts(`<a class="run"${source}</a>`, "a");
		return { at, tip: source.match(/data-lines="([^"]*)"/)?.[1] ?? "" };
	};
	for (const pair of [
		[start, mid],
		[longStart, longMid],
	]) {
		delay(now, voice, pair[0], "downlink.ttfa_ms");
		delay(now, voice, pair[1], key);
		expect(pair.flatMap((scenario) => texts(reply(now, scenario), ".heads"))).toEqual([
			expect.stringMatching(/^Added Starts \S+\sm?s Reply starts Reply lost/),
			expect.stringMatching(/^\S+\sm?s\sReply delay added Reply lost/),
		]);
	}
	// The delay after the first speech is in plain sight beside it, so a fast start can't hide a stall.
	expect(bar(start, "moq-js-direct").at).toMatch(/Reply delay added: 4\.32\s?s\s+Reply starts: /);
	expect(bar(start, "moq-js-direct").tip).toContain("Reply delay added: 4.32");
	expect(bar(mid, "moq-js-direct").at).toMatch(/Reply delay added: 4\.32/);
	expect(bar(mid, "moq-js-direct").at).not.toContain("Reply starts");
	expect(bar(start, "ws-opus").at).toContain("Reply starts: never");
	expect(bar(start, "ws-opus").tip).toContain("Reply delay added: never");
	const said = (scenario: string) => texts(now.html.get(`/voice/${scenario}/`) ?? "", ".take p").join();
	expect(said(start)).toMatch(/to start, 4\.32\s?s added, \S+ heard, \S+ received, \d+ gaps?/);
	expect(said(start)).toContain("never arrived, never arrived");
	expect(said(mid)).toMatch(/4\.32\s?s added, [^,]+ to start, \S+ heard, \S+ received, \d+ gaps?/);
	const old = reply(before, "tts-blackout-2000");
	expect(old).toContain("Reply behind, p95");
	for (const word of ["Reply delay added", "Reply starts", "Added"]) expect(old).not.toContain(word);
}, 60_000);

const calls = (page: string) => page.startsWith("/voice/");

async function buildCases() {
	const av = whole(raw());
	const keys = Object.keys(av.metrics).filter((key) => key.startsWith("resources."));
	expect(keys).toHaveLength(6);
	for (const key of keys) delete av.metrics[key];
	av.notes = av.notes?.filter((note) => !note.metrics?.some((key) => keys.includes(key)));
	for (const cell of Object.values(av.cells)) {
		if (cell.status !== "ok") continue;
		for (const key of keys) {
			delete cell.summary[key];
			for (const seed of Object.values(cell.seeds)) delete seed.metrics[key];
		}
	}
	const next = raw().schema_version + 1;
	const [unknown, synthetic, retainedAV, videoOnly, voiceOnly, empty] = await Promise.all([
		build({ BENCH_DATA: folder({ av: { ...raw(), schema_version: next } }) }),
		build({ BENCH_DATA: data, BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ av }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ av: whole(raw()) }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ voice: whole(rawVoice()) }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder(), BENCH_PUBLIC: "1" }),
	]);
	return { next, unknown, synthetic, retainedAV, videoOnly, voiceOnly, empty };
}

let cases: Awaited<ReturnType<typeof buildCases>>;
beforeAll(async () => {
	cases = await buildCases();
}, 30_000);

test("the build stops on an unknown schema version", () => {
	expect(cases.unknown.code).not.toBe(0);
	expect(cases.unknown.text).toContain(`unknown epoch 1, schema version ${cases.next}`);
});

test("a public build stops on data that was not published", () => {
	expect(cases.synthetic.code).not.toBe(0);
	expect(cases.synthetic.text).toContain("a public build cannot show synthetic data");
});

test("builds retained A/V runs from before per-role resources were recorded", () => {
	const { code, text, broken } = cases.retainedAV;
	expect([code, text, broken]).toEqual([0, "", []]);
});

test("a public build with only video calls has no trace of Voice", () => {
	const { code, text, html, home, pages, broken } = cases.videoOnly;
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Voice AI");
	expect(pages.filter(calls)).toEqual([]);
	expect(pages).toContain("/data/");
	expect(home).toContain('href="/video/"');
	// One run has no trend to link to yet.
	expect(html.get("/video/")).not.toContain('href="/trends/"');
	expect(pages).toContain("/trends/");
});

test("a public build with only Voice calls is about nothing else", () => {
	const { code, text, html, home, pages, broken } = cases.voiceOnly;
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Video");
	expect(pages.filter((page) => !calls(page))).toEqual(["/404.html", "/"]);
	expect(pages).toContain("/voice/");
	expect(pages).toContain("/voice/data/");
	expect(html.get("/voice/")).not.toContain('href="/voice/trends/"');
	expect(pages).toContain("/voice/trends/");
});

test("before the first run, a public build only says that there is none", () => {
	const { code, text, pages, home } = cases.empty;
	expect([code, text]).toEqual([0, ""]);
	expect(pages).toEqual(["/404.html", "/"]);
	expect(home).toContain("No results are published yet");
	expect(home).toContain("noindex");
	expect([...home.matchAll(/<a [^>]*href="([^"]*)"/g)].map(([, href]) => href).sort()).toEqual([
		"#main",
		"/",
		...Array(3).fill("https://github.com/moq-dev/bench"),
	]);
});
