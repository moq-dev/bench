import { beforeAll, expect, test } from "bun:test";
import { accept, acceptVoice, build, data, folder, raw, rawVoice, texts, voice, whole } from "./fixture";

test("reads a run it knows", () => {
	expect(accept(raw()).base).toBe("/runs/1/x/");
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
	expect(call.schema_version).toBe(20);
	call.scenarios["blackout-1500-mid"].links.down.steps = [];
	expect(() => acceptVoice(call)).toThrow("both directions");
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
	const [unknown, synthetic, retained, videoOnly, voiceOnly, empty] = await Promise.all([
		build({ BENCH_DATA: folder({ av: { ...raw(), schema_version: next } }) }),
		build({ BENCH_DATA: data, BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ av }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ av: whole(raw()) }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder({ voice: whole(rawVoice()) }), BENCH_PUBLIC: "1" }),
		build({ BENCH_DATA: folder(), BENCH_PUBLIC: "1" }),
	]);
	return { next, unknown, synthetic, retained, videoOnly, voiceOnly, empty };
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
	const { code, text, broken } = cases.retained;
	expect([code, text, broken]).toEqual([0, "", []]);
});

test("a public build with only video calls has no trace of Voice", () => {
	const { code, text, home, pages, broken } = cases.videoOnly;
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Voice AI");
	expect(pages.filter(calls)).toEqual([]);
	expect(pages).toContain("/data/");
	// One run has no trend to link to yet.
	expect(home).not.toContain('href="/trends/"');
	expect(pages).toContain("/trends/");
});

test("a public build with only Voice calls is about nothing else", () => {
	const { code, text, home, pages, broken } = cases.voiceOnly;
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Video calls");
	// The same page answers at both addresses, and search engines keep the one that lasts.
	expect(home).toContain('rel="canonical" href="https://bench.moq.dev/voice/"');
	expect(texts(home, "h1")).toEqual(["What a bad network does to a voice AI call"]);
	expect(pages.filter((page) => !calls(page))).toEqual(["/404.html", "/"]);
	expect(pages).toContain("/voice/");
	expect(pages).toContain("/voice/data/");
	expect(home).not.toContain('href="/voice/trends/"');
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
		"https://github.com/moq-dev/bench",
		"https://github.com/moq-dev/bench",
	]);
});
