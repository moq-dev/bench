// Runs the built site and its Worker in workerd, against a local R2 bucket.

import { afterAll, beforeAll, expect, test } from "bun:test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { R2Bucket } from "@cloudflare/workers-types";
import { getPlatformProxy } from "wrangler";
import { site } from "./fixture";

const KEY = "runs/1/2020-01-01T0000Z-0000000/a/b/c/sender/1/comparison.mp4";
const REPORTS = [
	["summary.json", "application/json"],
	["results.md", "text/markdown; charset=utf-8"],
	["charts/delay.svg", "image/svg+xml"],
];
const SUITES = [
	["latest", "runs/1/video"],
	["voice-latest", "runs/voice-epoch-1/voice"],
];
const BODY = new Uint8Array(1000).map((_, i) => i % 251);
let server: Bun.Subprocess;
let origin = "";

beforeAll(async () => {
	const state = mkdtempSync(join(tmpdir(), "bench-r2-"));
	const { env, dispose } = await getPlatformProxy<{ RUNS: R2Bucket }>({
		configPath: join(site, "wrangler.jsonc"),
		persist: { path: join(state, "v3") },
	});
	await env.RUNS.put(KEY, BODY, {
		httpMetadata: { contentType: "video/mp4", cacheControl: "public, max-age=31536000, immutable" },
	});
	for (const [alias, prefix] of SUITES) {
		await env.RUNS.put(`${alias}.json`, JSON.stringify({ runs: [{ run: `${prefix}/run.json` }] }), {
			httpMetadata: { contentType: "application/json" },
		});
		for (const [file, contentType] of REPORTS) {
			await env.RUNS.put(`${prefix}/${file}`, prefix, {
				httpMetadata: { contentType, cacheControl: "public, max-age=31536000, immutable" },
			});
		}
		await env.RUNS.put(
			`${prefix}/files.json`,
			JSON.stringify(Object.fromEntries(REPORTS.map(([file]) => [file, {}]))),
			{
				httpMetadata: { contentType: "application/json" },
			},
		);
	}
	await dispose();
	const child = Bun.spawn(["bun", "wrangler", "dev", "--port", "0", "--ip", "127.0.0.1", "--persist-to", state], {
		cwd: site,
		env: { ...process.env, WRANGLER_SEND_METRICS: "false" },
		stdin: "ignore",
		stdout: "pipe",
		stderr: "inherit",
	});
	server = child;
	let log = "";
	for await (const chunk of child.stdout.pipeThrough(new TextDecoderStream())) {
		log += chunk;
		origin = /Ready on (http:\S+)/.exec(log)?.[1] ?? "";
		if (origin) return;
	}
	throw new Error(`the Worker did not start:\n${log}`);
}, 60_000);

afterAll(async () => {
	server.kill();
	await server.exited;
});

const ask = (path: string, init?: RequestInit) => fetch(`${origin}/${path}`, init);

test("serves a file with the metadata the publisher set", async () => {
	const found = await ask(KEY);
	expect(found.status).toBe(200);
	expect(found.headers.get("content-type")).toBe("video/mp4");
	expect(found.headers.get("cache-control")).toContain("immutable");
	expect(found.headers.get("access-control-allow-origin")).toBe("*");
	expect(await found.bytes()).toEqual(BODY);
	const head = await ask(KEY, { method: "HEAD" });
	expect([head.status, head.headers.get("content-length")]).toEqual([200, "1000"]);
});

test.each([
	["bytes=0-99", 206, "bytes 0-99/1000", 0, 100],
	["bytes=900-", 206, "bytes 900-999/1000", 900, 1000],
	["bytes=900-5000", 206, "bytes 900-999/1000", 900, 1000],
	["bytes=-50", 206, "bytes 950-999/1000", 950, 1000],
	["bytes=-5000", 206, "bytes 0-999/1000", 0, 1000],
	["bytes=-0", 200, null, 0, 1000],
	["bytes=9-1", 200, null, 0, 1000],
	["bytes=0-1,5-6", 200, null, 0, 1000],
])("answers %s", async (range, status, header, from, to) => {
	const found = await ask(KEY, { headers: { Range: range } });
	expect([found.status, found.headers.get("content-range")]).toEqual([status, header]);
	expect(await found.bytes()).toEqual(BODY.slice(from, to));
});

test("refuses a range past the end", async () => {
	const found = await ask(KEY, { headers: { Range: "bytes=1000-" } });
	expect([found.status, found.headers.get("content-range")]).toEqual([416, "bytes */1000"]);
});

test("saves a transfer when nothing changed", async () => {
	const etag = (await ask(KEY)).headers.get("etag") ?? "";
	expect((await ask(KEY, { headers: { "If-None-Match": etag } })).status).toBe(304);
});

test("returns the correct status for failed write preconditions", async () => {
	expect((await ask(KEY, { headers: { "If-Match": '"missing"' } })).status).toBe(412);
});

test("evaluates report preconditions before cache revalidation", async () => {
	const path = "latest/summary.json";
	const etag = (await ask(path)).headers.get("etag") ?? "";
	const past = new Date(0).toUTCString();
	const status = async (headers: Record<string, string>) => (await ask(path, { headers })).status;
	expect(await status({ "If-Match": etag, "If-None-Match": etag })).toBe(304);
	expect(await status({ "If-Match": '"missing"', "If-None-Match": etag })).toBe(412);
	expect(await status({ "If-Unmodified-Since": past, "If-None-Match": etag })).toBe(412);
	expect(await status({ "If-Match": etag, "If-Unmodified-Since": past })).toBe(200);
});

test("answers a missing file as JSON, and a missing page as a page", async () => {
	const file = await ask("runs/1/nope/run.json");
	expect([file.status, await file.json()]).toEqual([404, { error: "runs/1/nope/run.json does not exist" }]);
	expect((await ask("voice-latest.json")).headers.get("content-type")).toStartWith("application/json");
	const page = await ask("nope");
	expect(page.status).toBe(404);
	expect(await page.text()).toContain("Nothing here");
});

test("serves the site's own pages", async () => {
	expect((await ask("")).status).toBe(200);
	expect((await ask("llms.txt")).headers.get("content-type")).toStartWith("text/plain");
	expect((await ask("trends/bufferbloat/clean.json")).status).toBe(200);
	for (const old of ["bufferbloat", "bufferbloat/", "livetok-parity", "livetok-parity/"]) {
		const redirect = await ask(old, { redirect: "manual" });
		expect([old, redirect.status, redirect.headers.get("location")]).toEqual([old, 302, "/video/"]);
	}
});

test("never writes", async () => {
	for (const method of ["POST", "PUT", "DELETE"]) expect((await ask("latest.json", { method })).status).toBe(405);
	expect(await (await ask("latest.json")).json()).toEqual({ runs: [{ run: "runs/1/video/run.json" }] });
});

test.each(SUITES)("serves immutable reports and resolves %s through its own pointer", async (alias, prefix) => {
	for (const [file, type] of REPORTS) {
		for (const key of [prefix, alias]) {
			const url = `${key}/${file}`;
			const found = await ask(url);
			expect(found.status).toBe(200);
			expect(found.headers.get("access-control-allow-origin")).toBe("*");
			expect(found.headers.get("content-type")).toBe(type);
			expect(found.headers.get("cache-control")).toContain(key === prefix ? "immutable" : "max-age=60");
			expect(await found.text()).toBe(prefix);
			const head = await ask(url, { method: "HEAD" });
			expect(head.headers.get("content-length")).toBe(String(prefix.length));
			expect(head.headers.get("etag")).toBe(found.headers.get("etag"));
		}
	}
	expect((await ask(`${alias}/charts/retired.svg`)).status).toBe(404);
	expect((await ask(`${alias}/run.json`)).status).toBe(404);
});
