// Serves the bucket's JSON and media beside the static site, with byte ranges for video.
// Static assets answer first, so only their misses and the paths in `run_worker_first` get here.

interface Env {
	ASSETS: Fetcher;
	RUNS: R2Bucket;
}

/** Only what the publisher writes: the pointers, and files of a run. */
const KEY = /^(?:(?:[a-z]+-)?latest\.json|runs\/[\w.-]+\/[\w./-]+\.(?:json|jsonl|toml|mp4|wav|svg|md))$/;

const REPORT = /^(latest|voice-latest)\/(summary\.json|results\.md|charts\/[\w-]+\.svg)$/;
const REPORT_FILE = /^(runs\/[\w.-]+\/[\w./-]+)\/(summary\.json|results\.md|charts\/[\w-]+\.svg)$/;

export default {
	async fetch(request: Request, env: Env): Promise<Response> {
		const url = new URL(request.url);
		let key = url.pathname.slice(1);
		const report = REPORT.exec(key);
		if (!report && !KEY.test(key)) {
			const page = await env.ASSETS.fetch(new Request(new URL("/404", url)));
			return new Response(page.body, { status: 404, headers: page.headers });
		}
		// Anyone's page or agent may read the results.
		const headers = new Headers({ "Access-Control-Allow-Origin": "*", "X-Content-Type-Options": "nosniff" });
		if (request.method !== "GET" && request.method !== "HEAD") {
			headers.set("Allow", "GET, HEAD");
			return new Response("Method not allowed\n", { status: 405, headers });
		}

		// One conditional pointer write switches every alias, including charts added or retired this month.
		if (report) {
			const pointer = await env.RUNS.get(`${report[1]}.json`);
			const latest = await pointer?.json<{ runs: { run: string }[] }>();
			const run = latest?.runs[0]?.run;
			if (!run) return missing(key, headers);
			key = run.replace(/run\.json$/, report[2]);
		}
		const reportFile = REPORT_FILE.exec(key);
		if (reportFile) {
			const manifest = await env.RUNS.get(`${reportFile[1]}/files.json`);
			const files = await manifest?.json<Record<string, unknown>>();
			if (!files?.[reportFile[2]]) return missing(key, headers);
		}

		if (request.method === "HEAD") {
			const found = await env.RUNS.head(key);
			if (!found) return missing(key, headers);
			describe(found, headers, !!report);
			headers.set("Content-Length", String(found.size));
			return new Response(null, { headers });
		}

		const range = parse(request.headers.get("Range"));
		// R2 returns the same bodyless object for every failed condition. Leave
		// cache revalidation to R2 and check the 412 conditions on that same version.
		const onlyIf = new Headers(request.headers);
		onlyIf.delete("If-Match");
		onlyIf.delete("If-Unmodified-Since");
		let found: R2Object | R2ObjectBody | null;
		try {
			found = await env.RUNS.get(key, { range, onlyIf });
		} catch (error) {
			// R2 throws on a range outside the object.
			const held = range && (await env.RUNS.head(key));
			if (!held) throw error;
			headers.set("Content-Range", `bytes */${held.size}`);
			return new Response(null, { status: 416, headers });
		}
		if (!found) return missing(key, headers);
		describe(found, headers, !!report);
		if (preconditionFailed(request.headers, found)) {
			if ("body" in found) await found.body.cancel();
			return new Response(null, { status: 412, headers });
		}
		if (!("body" in found)) return new Response(null, { status: 304, headers });
		if (!range) {
			headers.set("Content-Length", String(found.size));
			return new Response(found.body, { headers });
		}
		const first = "suffix" in range ? Math.max(0, found.size - range.suffix) : range.offset;
		const length = Math.min("suffix" in range ? range.suffix : (range.length ?? found.size), found.size - first);
		headers.set("Content-Range", `bytes ${first}-${first + length - 1}/${found.size}`);
		headers.set("Content-Length", String(length));
		return new Response(found.body, { status: 206, headers });
	},
};

/** RFC 9110 §13.2.2 gives a strong If-Match comparison priority over the date. */
function preconditionFailed(headers: Headers, found: R2Object) {
	const match = headers.get("If-Match");
	if (match !== null) return match !== "*" && !match.split(",").some((tag) => tag.trim() === found.httpEtag);
	const since = headers.get("If-Unmodified-Since");
	return since !== null && Math.floor(found.uploaded.getTime() / 1000) > Date.parse(since) / 1000;
}

/** Copy the type and caching the publisher set, and offer ranges. */
function describe(found: R2Object, headers: Headers, alias: boolean) {
	found.writeHttpMetadata(headers);
	if (alias) headers.set("Cache-Control", "public, max-age=60");
	headers.set("ETag", found.httpEtag);
	headers.set("Accept-Ranges", "bytes");
}

/** Read a single byte range. Anything else gets the whole object, as HTTP allows. */
function parse(header: string | null): { offset: number; length?: number } | { suffix: number } | undefined {
	const [, first, last] = /^bytes=(\d*)-(\d*)$/.exec(header ?? "") ?? [];
	if (first) {
		const offset = Number(first);
		if (!last) return { offset };
		return Number(last) >= offset ? { offset, length: Number(last) - offset + 1 } : undefined;
	}
	return Number(last) > 0 ? { suffix: Number(last) } : undefined;
}

function missing(key: string, headers: Headers): Response {
	return Response.json({ error: `${key} does not exist` }, { status: 404, headers });
}
