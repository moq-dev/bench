// Fetches the recordings that the pages are drawn from into BENCH_DATA, which `python3 -m publish pull` leaves in the
// bucket. Usage: BENCH_DATA=<folder> bun run evidence [origin]

import { existsSync, mkdirSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { latest } from "@/lib/data";
import { where } from "@/lib/evidence";
import { recordings as video } from "@/lib/video";
import { recordings as voice } from "@/lib/voice/chart";

const root = process.env.BENCH_DATA;
if (!root) throw new Error("set BENCH_DATA");
const [origin = "https://bench.moq.dev"] = process.argv.slice(2);
const [calls, talks] = [latest(), latest("voice")];
const paths = [
	...(calls ? video(calls).map((each) => where(calls, each)) : []),
	...(talks ? voice(talks).map((each) => where(talks, each)) : []),
].filter((path) => !existsSync(join(root, path)));

const queue = paths.values();
await Promise.all(
	Array.from({ length: 16 }, async () => {
		for (const path of queue) {
			const response = await fetch(new URL(path, `${origin}/`), { signal: AbortSignal.timeout(60_000) });
			if (!response.ok) throw new Error(`${response.url} answered ${response.status}`);
			const body = Buffer.from(await response.arrayBuffer());
			const file = join(root, path);
			mkdirSync(dirname(file), { recursive: true });
			// A build takes any file that is there, so never leave half of one.
			writeFileSync(`${file}.part`, body);
			renameSync(`${file}.part`, file);
		}
	}),
);
console.log(`Fetched ${paths.length} recordings from ${origin}`);
