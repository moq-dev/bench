import type { Mode, Run, Seed } from "./data";
import type { VoiceRun, VoiceSeed } from "./voice/run";

const bound = (ms: number | null | undefined, empty: string) => (ms == null ? empty : `${ms} ms`);
function budget(
	min: number | null | undefined,
	max: number | null | undefined,
	floor?: number | null,
	ceiling?: number | null,
) {
	if (min == null && max == null && floor == null && ceiling == null) return "None requested";
	return `Requested min ${bound(min, "default")}, max ${bound(max, "default")}. Applied min ${bound(floor, "not enforced")}, max ${bound(ceiling, "not enforced")}.`;
}

interface Card {
	id: string;
	adapter: Run["adapters"][string];
	facts: [string, string][];
	source: { url: string; label: string } | null;
	cpu: number | null;
}

/** Select one labeled example per stack. Never borrow another scenario's observations to fill a gap. */
export function cards(run: Run | VoiceRun, scenario?: string) {
	const entries = Object.entries(run.cells);
	return Object.entries(run.adapters)
		.sort(([, a], [, b]) => a.label.localeCompare(b.label, "en", { sensitivity: "base" }))
		.flatMap<Card>(([id, adapter]) => {
			const prefix = scenario ? `${id}/${scenario}/` : `${id}/`;
			const matching = entries.filter(([path]) => path.startsWith(prefix));
			if (!matching.length) return [];
			const measured = matching.filter(([, cell]) => cell.status === "ok");
			const example = measured.find(([path]) => path.endsWith("/sender")) ?? measured[0];
			const facts: [string, string][] = [
				["Stack", adapter.stack],
				["Transport & topology", `${adapter.transport}, ${adapter.topology}`],
				[
					"Versions / SHAs",
					Object.entries(adapter.versions ?? {})
						.map(([name, version]) => `${name} ${version}`)
						.join(", ") || "Not observed",
				],
			];
			const card = { id, adapter, facts };
			if (!example || example[1].status !== "ok") return [{ ...card, source: null, cpu: null }];
			const [path, cell] = example;
			const key = path.slice(id.length + 1, path.lastIndexOf("/"));
			const mode = path.split("/").at(-1) as Mode;
			const number = run.seeds[0];
			const seed: Seed | VoiceSeed = cell.seeds[number];
			const source = {
				url: `${run.base}${path}/${number}/adapter.json`,
				label: `${run.scenarios[key].label} · ${mode} · seed ${number}`,
			};
			const cpuValues = measured.flatMap(([, found]) =>
				found.status === "ok"
					? Object.values<Seed | VoiceSeed>(found.seeds).flatMap((s) =>
							"cpu_limited_pct" in s && s.cpu_limited_pct != null ? [s.cpu_limited_pct] : [],
						)
					: [],
			);
			const cpu = cpuValues.length ? Math.max(...cpuValues) : null;
			const audio = "codec" in seed ? seed.codec : undefined;
			if ("suites" in run && "layers" in seed) {
				const config = run.scenarios[key];
				const seen = seed.latency_budget;
				const link = mode === "sender" ? config.links.sender.up : config.links.receiver.down;
				facts.push(
					["Video encoder / decoder", `${seed.encoder} / ${seed.decoder}`],
					["H.264 profile", seed.h264_profile],
					["Audio target", `${seed.audio_bitrate_bps} bps`],
					[
						"Latency budget",
						budget(
							seen ? seen.requested_min_ms : config.min_latency_ms,
							seen ? seen.requested_max_ms : config.max_latency_ms,
							seen?.applied_min_ms,
							seen?.applied_max_ms,
						),
					],
					["Propagation delay", `${link.delay_ms} ms on the impaired ${mode === "sender" ? "uplink" : "downlink"}`],
				);
				if (seed.layers?.length) {
					const layers = seed.layers.map(({ name, width, height }) =>
						width && height ? `${name} (${width}×${height})` : name,
					);
					facts.push([adapter.topology === "sfu" ? "Simulcast layers" : "Ladder renditions", layers.join(", ")]);
				}
			} else if ("groups" in run && "codec" in seed) {
				const config = run.scenarios[key];
				facts.push(
					["Audio encoder / decoder", `${seed.encoder} / ${seed.decoder ?? "Never ran"}`],
					["Audio codec", `${seed.codec.name} · ${seed.codec.bits_per_second} bps`],
					["Max latency", budget(config.min_latency_ms, config.budget_ms, seed.min_latency_ms, seed.budget_ms)],
					["Scenario disclosure", config.about],
				);
			}
			const opus = "codec" in seed ? seed.codec.opus_mode : seed.opus_mode;
			if (audio?.name !== "pcm16") facts.push(["Opus mode", opus ?? "Not observed"]);
			facts.push(["Media route", seed.hop.local ? `${seed.hop.local} → ${seed.hop.remote}` : seed.hop.remote]);
			return [{ ...card, source, cpu }];
		});
}

interface Socket {
	local: string | null;
	remote: string;
	monotonic_ms: number;
}

/** These observations live only in adapter.json, which public builds do not download. */
export function extras(raw: {
	audio_decoder?: string;
	audio_codec?: string;
	video_codec?: string;
	signaling?: Socket[];
	agent?: { signaling?: Socket[] };
	simulcast?: { encodings: { rid: string; max_bitrate?: number }[] };
	publisher_reports?: { renditions: Record<string, { bitrate?: number }> }[];
}) {
	const facts: [string, string][] = [];
	const sockets = [...(raw.signaling ?? []), ...(raw.agent?.signaling ?? [])];
	const hosts = [...new Set(sockets.map(({ remote }) => remote.replace(/:\d+$/, "")))];
	const onLink = hosts.every((host) => /^10\.231\.0\.[123]$/.test(host));
	facts.push([
		"Signaling path",
		hosts.length ? `${onLink ? "On impaired link" : "Observed hosts"} · ${hosts.join(", ")}` : "Not observed",
	]);
	if (raw.audio_codec) facts.push(["Audio codec", raw.audio_codec]);
	if (raw.audio_decoder) facts.push(["Audio decoder", raw.audio_decoder]);
	const limits = raw.simulcast?.encodings.flatMap((layer) =>
		layer.max_bitrate == null ? [] : [`${layer.rid} · ${layer.max_bitrate} bps`],
	);
	if (limits?.length) facts.push(["Video bitrate limits", limits.join(", ")]);
	// Publisher reports sample adaptive encoder targets. They cannot prove a configured ceiling.
	const targets = new Map<string, { first: number; peak: number }>();
	for (const { renditions } of raw.publisher_reports ?? []) {
		for (const [name, { bitrate }] of Object.entries(renditions)) {
			if (bitrate == null || name === "audio" || name.endsWith(".opus")) continue;
			const target = targets.get(name);
			if (target) target.peak = Math.max(target.peak, bitrate);
			else targets.set(name, { first: bitrate, peak: bitrate });
		}
	}
	if (targets.size) {
		const rates = Array.from(targets, ([name, { first, peak }]) => `${name} · ${first} / ${peak} bps`);
		facts.push(["Video targets, first / highest observed", rates.join(", ")]);
	} else if (raw.video_codec && !limits?.length) facts.push(["Video bitrate target", "Not observed"]);
	return facts;
}
