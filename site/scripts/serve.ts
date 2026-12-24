// Runs the built site and its Worker locally, with the bucket filled from BENCH_DATA.
// Usage: BENCH_DATA=<folder> bun scripts/serve.ts [port] [address]

import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, extname, join, relative } from "node:path";
import type { R2Bucket } from "@cloudflare/workers-types";
import { getPlatformProxy } from "wrangler";

const root = process.env.BENCH_DATA;
if (!root) throw new Error("set BENCH_DATA");
const site = join(import.meta.dir, "..");
const state = join(site, ".wrangler/state");
const types: Record<string, string> = {
	".json": "application/json",
	".jsonl": "application/x-ndjson",
	".toml": "application/toml",
	".mp4": "video/mp4",
	".wav": "audio/wav",
};

/** List files, following the links `python3 -m publish preview` makes to the evidence. */
function* walk(folder: string): Generator<string> {
	for (const name of readdirSync(folder)) {
		const path = join(folder, name);
		if (statSync(path).isDirectory()) yield* walk(path);
		else yield path;
	}
}

const { env, dispose } = await getPlatformProxy<{ RUNS: R2Bucket }>({
	configPath: join(site, "wrangler.jsonc"),
	persist: { path: `${state}/v3` },
});
// Pages link only to the newest run's evidence. Older runs feed the trends through run.json.
const files = ["latest.json", "voice-latest.json"].flatMap((pointer) => {
	const [newest, ...older] = JSON.parse(readFileSync(join(root, pointer), "utf8")).runs.map(
		(entry: { run: string }) => entry.run,
	);
	const evidence = newest ? [...walk(join(root, dirname(newest)))].map((path) => relative(root, path)) : [];
	return [pointer, ...older, ...evidence];
});
const held = new Set<string>();
for (let cursor: string | undefined, more = true; more; ) {
	const page = await env.RUNS.list({ cursor });
	for (const object of page.objects) held.add(`${object.key} ${object.size}`);
	more = page.truncated;
	cursor = page.truncated ? page.cursor : undefined;
}
let copied = 0;
const queue = files.values();
await Promise.all(
	Array.from({ length: 16 }, async () => {
		for (const path of queue) {
			const body = readFileSync(join(root, path));
			if (path.startsWith("runs/") && held.has(`${path} ${body.length}`)) continue;
			await env.RUNS.put(path, body, { httpMetadata: { contentType: types[extname(path)] } });
			copied++;
		}
	}),
);
await dispose();
console.log(`Copied ${copied} of ${files.length} files into the local bucket`);

const [port = "8787", address = "127.0.0.1"] = process.argv.slice(2);
const server = Bun.spawn(["bun", "wrangler", "dev", "--port", port, "--ip", address, "--persist-to", state], {
	cwd: site,
	stdio: ["ignore", "inherit", "inherit"],
});
process.on("SIGTERM", () => server.kill());
process.on("SIGINT", () => server.kill());
process.exit(await server.exited);
