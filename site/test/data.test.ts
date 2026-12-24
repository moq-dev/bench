import { expect, test } from "bun:test";
import { accept, build, data, folder, raw } from "./fixture";

test("reads a run it knows", () => {
	expect(accept(raw()).base).toBe("/runs/1/x/");
});

test("refuses formats, epochs, schemas and kinds it does not know", () => {
	expect(() => accept({ ...raw(), format: 2 })).toThrow("unknown format");
	expect(() => accept({ ...raw(), epoch: 2 })).toThrow("unknown epoch 2");
	expect(() => accept({ ...raw(), schema_version: 5 })).toThrow("schema version 5");
	expect(() => accept({ ...raw(), kind: "draft" })).toThrow("unknown kind");
});

test("refuses a published run with a gap", () => {
	expect(() => accept({ ...raw(), kind: "published" })).toThrow("in a published run");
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

test("the build stops on an unknown schema version", async () => {
	const { code, text } = await build({ BENCH_DATA: folder({ ...raw(), schema_version: 5 }) });
	expect(code).not.toBe(0);
	expect(text).toContain("unknown epoch 1, schema version 5");
}, 30_000);

test("a public build stops on data that was not published", async () => {
	const { code, text } = await build({ BENCH_DATA: data, BENCH_PUBLIC: "1" });
	expect(code).not.toBe(0);
	expect(text).toContain("a public build cannot show synthetic data");
}, 30_000);

test("a public build shows a complete published run without a warning", async () => {
	const whole = raw();
	const measured = Object.values(whole.cells).find((cell) => cell.status === "ok");
	if (!measured) throw new Error("no measured cell");
	for (const [name, cell] of Object.entries(whole.cells)) if (cell.status !== "ok") whole.cells[name] = measured;
	const { code, text, home } = await build({ BENCH_DATA: folder({ ...whole, kind: "published" }), BENCH_PUBLIC: "1" });
	expect([code, code ? text : ""]).toEqual([0, ""]);
	expect(home).not.toContain("noindex");
	expect(home).not.toContain('class="warning');
}, 30_000);

test("before the first run, a public build only says that there is none", async () => {
	const { code, text, pages, home } = await build({ BENCH_DATA: folder(), BENCH_PUBLIC: "1" });
	expect([code, code ? text : ""]).toEqual([0, ""]);
	expect(pages).toEqual(["404.html", "index.html"]);
	expect(home).toContain("No results are published yet");
	expect(home).toContain("noindex");
	expect([...home.matchAll(/<a [^>]*href="([^"]*)"/g)].map(([, href]) => href).sort()).toEqual([
		"#main",
		"/",
		"https://github.com/moq-dev/bench",
		"https://github.com/moq-dev/bench",
	]);
}, 30_000);
