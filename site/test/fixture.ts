import {
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	rmSync,
	symlinkSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { gunzipSync } from "node:zlib";
import { load, parse, type Run } from "@/lib/data";
import { type Recording, where } from "@/lib/evidence";
import { recordings as video } from "@/lib/video";
import { recordings as talk } from "@/lib/voice/chart";
import type { VoiceRun } from "@/lib/voice/run";

export const site = join(import.meta.dir, "..");
export const data = process.env.BENCH_DATA ?? "";
if (!data) throw new Error("set BENCH_DATA to `python3 -m publish synthetic` output, and build the site from it first");

/** Every synthetic run, newest first. */
export const runs = load(data, "av");
export const run = runs[0];
export const voices = load(data, "voice");
export const voice = voices[0];

/** A fresh copy of a run's JSON, for a test to break. */
function bare<R extends { base: string }>(run: R) {
	const { base: _, ...rest } = structuredClone(run);
	return { format: 1, ...rest };
}
export const raw = () => bare(run);
export const rawVoice = () => bare(voice);

export const accept = (value: unknown) => parse(value, "/runs/1/x/run.json", "av");
export const acceptVoice = (value: unknown) => parse(value, "/runs/voice-epoch-1/x/run.json", "voice");

/** A run.json from before runs carried their own tables: retained published epochs 1 and 3. */
export function retained(epoch: number): ReturnType<typeof rawVoice> {
	const path = join(site, `../publish/fixtures/voice-epoch-${epoch}.json`);
	return JSON.parse((existsSync(path) ? readFileSync(path) : gunzipSync(readFileSync(`${path}.gz`))).toString());
}

/** The same run, as if every cell had passed. */
export function whole<R extends ReturnType<typeof raw> | ReturnType<typeof rawVoice>>(value: R): R {
	const scored = (name: string) => value.scenarios[name.split("/").slice(1, -1).join("/")].metrics.join();
	const cells = value.cells as Record<string, R["cells"][string]>;
	for (const [name, cell] of Object.entries(cells)) {
		if (cell.status === "ok") continue;
		const like = Object.keys(cells).find((each) => cells[each].status === "ok" && scored(each) === scored(name));
		if (!like) throw new Error(`no measured cell is like ${name}`);
		cells[name] = cells[like];
	}
	return { ...value, kind: "published" };
}

/** Put every recording that a run's pages draw where they look for it: the synthetic one of the same call, or else of any call. */
function evidence(root: string, base: string, value: { suite: string }) {
	const [own, list] =
		value.suite === "av"
			? [run, (from: unknown) => video(from as Run)]
			: [voice, (from: unknown) => talk(from as VoiceRun)];
	const source = (recording: Recording) => resolve(data, where(own, recording));
	const [spare] = list(own);
	for (const recording of list({ ...value, base })) {
		const file = join(root, where({ base }, recording));
		mkdirSync(dirname(file), { recursive: true });
		symlinkSync(existsSync(source(recording)) ? source(recording) : source(spare), file);
	}
}

/** Write a data folder that holds one run of each suite, or none. */
export function folder(held: { av?: ReturnType<typeof raw>; voice?: ReturnType<typeof rawVoice> } = {}): string {
	const root = mkdtempSync(join(tmpdir(), "bench-site-"));
	for (const [suite, pointer] of [
		["av", "latest.json"],
		["voice", "voice-latest.json"],
	] as const) {
		const value = held[suite];
		const run = `runs/${suite}/run.json`;
		const runs = value ? [{ run_id: value.run_id, started_at: value.started_at, run }] : [];
		if (value) {
			mkdirSync(join(root, `runs/${suite}`), { recursive: true });
			writeFileSync(join(root, run), JSON.stringify(value));
			evidence(root, `/runs/${suite}/`, value);
		}
		writeFileSync(join(root, pointer), JSON.stringify({ format: 1, suite, kind: "published", runs }));
	}
	return root;
}

/** Read a built site's pages by path. */
export async function read(dist: string): Promise<Map<string, string>> {
	const files = readdirSync(dist, { recursive: true, encoding: "utf8" }).filter((path) => path.endsWith(".html"));
	const page = async (file: string) =>
		[`/${file.replace(/index\.html$/, "")}`, await Bun.file(join(dist, file)).text()] as const;
	return new Map(await Promise.all(files.sort().map(page)));
}

/** Collect the text of every element that matches, in document order, with a space between its parts. Matches must not nest. */
export function texts(source: string, selector: string): string[] {
	const found: string[] = [];
	new HTMLRewriter()
		.on(selector, {
			element() {
				found.push("");
			},
			text(chunk) {
				found[found.length - 1] += chunk.text
					.replaceAll("&lt;", "<")
					.replaceAll("&#39;", "'")
					.replaceAll("&nbsp;", "\u00a0");
			},
		})
		.on(`${selector} *`, {
			element(part) {
				found[found.length - 1] += " ";
				if (part.canHaveContent)
					part.onEndTag(() => {
						found[found.length - 1] += " ";
					});
			},
		})
		.transform(source);
	return found.map((text) => text.replace(/[\n\t ]+/g, " ").trim());
}

/** Find links from any page to something that neither the site nor the bucket has. */
export function dead(html: Map<string, string>, dist: string, bucket = ""): string[] {
	const found: string[] = [];
	for (const [path, source] of html) {
		new HTMLRewriter()
			.on("a[href], link[href], script[src], video[src], audio[src], [data-src], [data-clip], [data-video]", {
				element(element) {
					const names = ["href", "src", "data-src", "data-clip", "data-video"];
					const [to] = (names.map((name) => element.getAttribute(name)).find(Boolean) ?? "").split(/[?#]/);
					if (!to.startsWith("/") || html.has(to)) return;
					if (!existsSync(join(dist, to)) && !(bucket && existsSync(join(bucket, to)))) found.push(`${path} to ${to}`);
				},
			})
			.transform(source);
	}
	return found;
}

/** Build the site into a scratch folder and report how it ended, with its pages, home page and dead links. */
export async function build(environment: Record<string, string | undefined>) {
	mkdirSync(join(site, ".astro"), { recursive: true });
	const out = mkdtempSync(join(site, ".astro/test-"));
	const cache = mkdtempSync(join(site, ".astro/cache-"));
	const vite = mkdtempSync(join(site, ".astro/vite-"));
	const child = Bun.spawn(["bun", "astro", "build", "--outDir", out], {
		cwd: site,
		// The data tests parallelize whole builds. Give each a single worker per pool.
		env: {
			...process.env,
			RAYON_NUM_THREADS: "1",
			ROLLDOWN_WORKER_THREADS: "1",
			TOKIO_WORKER_THREADS: "1",
			BENCH_DATA: undefined,
			BENCH_PUBLIC: undefined,
			BENCH_ASTRO_CACHE_DIR: cache,
			BENCH_ASTRO_VITE_CACHE_DIR: vite,
			...environment,
		},
		stdout: "pipe",
		stderr: "pipe",
	});
	const text = (await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text()])).join("");
	const code = await child.exited;
	const llms = code ? "" : readFileSync(join(out, "llms.txt"), "utf8");
	const html = code ? new Map<string, string>() : await read(out);
	// The copied run is not where its evidence is, so only links between pages count.
	const broken = dead(html, out).filter((link) => !/ to \/(runs\/|(voice-)?latest\.json$)/.test(link));
	rmSync(out, { recursive: true });
	rmSync(cache, { recursive: true });
	rmSync(vite, { recursive: true });
	return { code, llms, text: code ? text : "", html, pages: [...html.keys()], home: html.get("/") ?? "", broken };
}
