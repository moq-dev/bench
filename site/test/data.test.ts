import { expect, test } from "bun:test";
import type { AnyRun } from "@/lib/data";
import { readout } from "@/lib/readout";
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
	expect(() => accept({ ...raw(), schema_version: 15 })).toThrow("schema version 15");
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
	expect(call.schema_version).toBe(19);
	call.scenarios["blackout-1500-mid"].links.down.steps = [];
	expect(() => acceptVoice(call)).toThrow("both directions");
});

function omit(
	run: Pick<AnyRun, "cells" | "metrics"> & { scenarios: Record<string, { metrics: string[] }> },
	key: string,
) {
	delete run.metrics[key];
	for (const metric of Object.values(run.metrics)) {
		if (metric.with) metric.with = metric.with.filter((other) => other !== key);
	}
	for (const scenario of Object.values(run.scenarios)) {
		scenario.metrics = scenario.metrics.filter((other) => other !== key);
	}
	for (const cell of Object.values(run.cells)) {
		if (cell.status !== "ok") continue;
		delete cell.summary[key];
		for (const seed of Object.values(cell.seeds)) delete seed.metrics[key];
	}
}

for (const [avVersion, voiceVersion] of [
	[10, 15],
	[11, 16],
	[12, 17],
]) {
	test(`builds retained A/V schema ${avVersion} and Voice schema ${voiceVersion}`, async () => {
		const av = raw();
		av.schema_version = avVersion;
		omit(av, "link.offered_bitrate_bps");
		if (avVersion === 10) {
			for (const key of [
				"video.cadence_jitter_ms",
				"video.unreadable_frames",
				"av_sync.lip_sync_ms.p05",
				"av_sync.lip_sync_ms.abs_p95",
			])
				omit(av, key);
		}
		if (avVersion < 12) {
			for (const key of [
				"video.latency_ms.p99",
				"audio.latency_ms.p99",
				"av_sync.lip_sync_ms.p99",
				"video.recovery.time_to_720p_ms",
				"video.recovery.time_to_latency_ms",
			])
				omit(av, key);
		}
		const loaded = accept(av);
		expect(loaded.metrics["link.offered_bitrate_bps"].unavailable).toBe(true);
		expect(loaded.metrics["video.latency_ms.p99"].unavailable === true).toBe(avVersion < 12);
		const published = whole(av);
		if (avVersion < 12) {
			for (const scenario of Object.values(published.scenarios)) delete (scenario as { metrics?: string[] }).metrics;
		}
		const call = rawVoice();
		call.schema_version = voiceVersion;
		if (voiceVersion === 15) omit(call, "uplink.trailing_lost_ms");
		if (voiceVersion < 17) omit(call, "downlink.latency_ms.p99");
		for (const scenario of Object.values(call.scenarios)) {
			if (scenario.blackout_ms) scenario.links[scenario.direction === "up" ? "down" : "up"].steps = [];
		}
		expect(acceptVoice(call).metrics["downlink.latency_ms.p99"].unavailable === true).toBe(voiceVersion < 17);
		const { code, text, home, pages, broken } = await build({
			BENCH_DATA: folder({ av: published, voice: whole(call) }),
			BENCH_PUBLIC: "1",
		});
		expect([code, text, broken]).toEqual([0, "", []]);
		expect(home).toContain(`schema ${avVersion}`);
		expect(pages).toContain("/voice/");
		if (avVersion === 10) expect(home).not.toContain("Unreadable frame IDs");
	}, 30_000);
}

test("loads retained Voice schema 15 runs without an ending-loss metric", () => {
	const old = structuredClone(rawVoice());
	old.schema_version = 15;
	delete old.metrics["uplink.trailing_lost_ms"];
	for (const scenario of Object.values(old.scenarios)) {
		scenario.metrics = scenario.metrics.filter((key) => key !== "uplink.trailing_lost_ms");
	}
	for (const cell of Object.values(old.cells)) {
		if (cell.status !== "ok") continue;
		delete cell.summary["uplink.trailing_lost_ms"];
		for (const seed of Object.values(cell.seeds)) delete seed.metrics["uplink.trailing_lost_ms"];
	}
	const loaded = acceptVoice(old);
	expect(loaded.schema_version).toBe(15);
	expect(loaded.metrics["uplink.trailing_lost_ms"].short).toBe("lost at end");
	expect(loaded.metrics["uplink.trailing_lost_ms"].unavailable).toBe(true);
	for (const cell of Object.values(loaded.cells)) {
		if (cell.status === "ok") {
			expect(cell.summary["uplink.trailing_lost_ms"]).toBeNull();
			expect(readout(loaded, cell, "uplink.trailing_lost_ms").text).toBe("unavailable");
		}
	}
	const current = rawVoice();
	const measured = Object.values(current.cells).find((cell) => cell.status === "ok");
	if (!measured || measured.status !== "ok") throw new Error("no measured Voice cell");
	expect(readout(current, measured, "uplink.trailing_lost_ms").text).not.toBe("unavailable");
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

test("the build stops on an unknown schema version", async () => {
	const next = raw().schema_version + 1;
	const { code, text } = await build({ BENCH_DATA: folder({ av: { ...raw(), schema_version: next } }) });
	expect(code).not.toBe(0);
	expect(text).toContain(`unknown epoch 1, schema version ${next}`);
	const nextVoice = rawVoice().schema_version + 1;
	const voice = await build({ BENCH_DATA: folder({ voice: { ...rawVoice(), schema_version: nextVoice } }) });
	expect(voice.code).not.toBe(0);
	expect(voice.text).toContain(`unknown epoch 1, schema version ${nextVoice}`);
}, 30_000);

test("a public build stops on data that was not published", async () => {
	const { code, text } = await build({ BENCH_DATA: data, BENCH_PUBLIC: "1" });
	expect(code).not.toBe(0);
	expect(text).toContain("a public build cannot show synthetic data");
	// One suite's good run is no cover for the other's.
	const mixed = await build({ BENCH_DATA: folder({ av: whole(raw()), voice: rawVoice() }), BENCH_PUBLIC: "1" });
	expect(mixed.code).not.toBe(0);
	expect(mixed.text).toContain("a public build cannot show synthetic data");
}, 30_000);

const calls = (page: string) => page.startsWith("/voice/");

test("builds retained A/V runs from before per-role resources were recorded", async () => {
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
	const { code, text, broken } = await build({ BENCH_DATA: folder({ av }), BENCH_PUBLIC: "1" });
	expect([code, text, broken]).toEqual([0, "", []]);
}, 30_000);

test("a public build with only video calls has no trace of Voice", async () => {
	const { code, text, home, pages, broken } = await build({
		BENCH_DATA: folder({ av: whole(raw()) }),
		BENCH_PUBLIC: "1",
	});
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Voice AI");
	expect(pages.filter(calls)).toEqual([]);
	expect(pages).toContain("/data/");
	// One run has no trend to link to yet.
	expect(home).not.toContain('href="/trends/"');
	expect(pages).toContain("/trends/");
}, 30_000);

test("a public build with only Voice calls is about nothing else", async () => {
	const { code, text, home, pages, broken } = await build({
		BENCH_DATA: folder({ voice: whole(rawVoice()) }),
		BENCH_PUBLIC: "1",
	});
	expect([code, text, broken]).toEqual([0, "", []]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
	expect(home).not.toContain("Video calls");
	// The same page answers at both addresses, and search engines keep the one that lasts.
	expect(home).toContain('rel="canonical" href="https://bench.moq.dev/voice/"');
	expect(texts(home, "h1")).toEqual(["How live transports carry Voice AI under impairment"]);
	expect(pages.filter((page) => !calls(page))).toEqual(["/404.html", "/"]);
	expect(pages).toContain("/voice/");
	expect(pages).toContain("/voice/data/");
	expect(home).not.toContain('href="/voice/trends/"');
	expect(pages).toContain("/voice/trends/");
}, 30_000);

test("before the first run, a public build only says that there is none", async () => {
	const { code, text, pages, home } = await build({ BENCH_DATA: folder(), BENCH_PUBLIC: "1" });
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
}, 30_000);
