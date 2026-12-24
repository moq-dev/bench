import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { load, parse, type Run } from "@/lib/data";

export const site = join(import.meta.dir, "..");
export const data = process.env.BENCH_DATA ?? "";
if (!data) throw new Error("set BENCH_DATA to `python3 -m publish synthetic` output, and build the site from it first");

/** Every synthetic run, newest first. */
export const runs = load(data);
export const run = runs[0];

/** A fresh copy of the newest run's JSON, for a test to break. */
export function raw() {
	const { base: _, ...rest } = structuredClone(run);
	return { format: 1, suite: "av", ...rest };
}

export const accept = (value: unknown): Run => parse(value, "/runs/1/x/run.json");

/** Write a data folder that holds one run, or none. */
export function folder(value?: ReturnType<typeof raw>): string {
	const root = mkdtempSync(join(tmpdir(), "bench-site-"));
	const runs = value ? [{ run_id: value.run_id, started_at: value.started_at, run: "run.json" }] : [];
	if (value) writeFileSync(join(root, "run.json"), JSON.stringify(value));
	writeFileSync(join(root, "latest.json"), JSON.stringify({ format: 1, suite: "av", kind: "published", runs }));
	return root;
}

/** Build the site into a scratch folder and report how it ended, with its pages and the home page. */
export async function build(environment: Record<string, string | undefined>) {
	mkdirSync(join(site, ".astro"), { recursive: true });
	const out = mkdtempSync(join(site, ".astro/test-"));
	const child = Bun.spawn(["bun", "astro", "build", "--outDir", out], {
		cwd: site,
		env: { ...process.env, BENCH_DATA: undefined, BENCH_PUBLIC: undefined, ...environment },
		stdout: "pipe",
		stderr: "pipe",
	});
	const text = (await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text()])).join("");
	const code = await child.exited;
	const pages = readdirSync(out, { recursive: true, encoding: "utf8" }).filter((path) => path.endsWith(".html"));
	const home = code ? "" : await Bun.file(join(out, "index.html")).text();
	rmSync(out, { recursive: true });
	return { code, text, pages: pages.sort(), home };
}
