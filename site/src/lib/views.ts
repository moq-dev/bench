// The questions a reader can ask of the matrix, and how a run's rows are named and ordered.

import type { Adapter, AnyRun, Cell, Link, Mode, Note, ResourceRole, Run, Scenario } from "./data";

export interface View {
	id: string;
	label: string;
	/** The metric that leads each cell. Objective completeness views are shaded; trade-offs are neutral. */
	key: string;
	/** Context printed under it, besides whatever the metric itself requires. */
	also: string[];
}

/** Objective completeness views come first; subjective trade-offs follow as neutral stats with paired context. */
export const VIEWS: View[] = [
	{
		id: "frames",
		label: "Frames received",
		key: "video.frames_received_pct",
		also: ["video.effective_fps", "video.unreadable_frames"],
	},
	{
		id: "sound",
		label: "Sound received",
		key: "audio.audio_coverage_pct",
		also: ["audio.silence_pct"],
	},
	{
		id: "freeze",
		label: "Frozen picture",
		key: "video.freeze_pct",
		also: ["video.max_freeze_ms", "video.cadence_jitter_ms"],
	},
	{
		id: "video-delay",
		label: "Video delay",
		key: "video.latency_ms.p95",
		also: ["video.latency_ms.p50"],
	},
	{
		id: "picture",
		label: "Picture quality",
		key: "video.vmaf.mean",
		also: [],
	},
	{ id: "voice", label: "Voice quality", key: "audio.visqol_mos", also: [] },
	{
		id: "audio-delay",
		label: "Audio delay",
		key: "audio.latency_ms.p95",
		also: ["audio.latency_ms.p50"],
	},
	{
		id: "sync",
		label: "Lip sync",
		key: "av_sync.lip_sync_ms.p50",
		also: ["av_sync.lip_sync_ms.abs_p95", "av_sync.within_45ms_pct"],
	},
	{
		id: "startup",
		label: "Time to 720p",
		key: "startup.time_to_720p_ms",
		also: ["startup.time_to_first_frame_ms", "startup.time_to_first_audio_ms"],
	},
];

export function resources(...roles: ResourceRole[]) {
	return {
		label: "Resources",
		keys: roles.flatMap((role) => [`resources.${role}.cpu_per_s`, `resources.${role}.peak_rss_mb`]),
	};
}

/** Tables on a scenario page. */
export const TABLES = [
	{
		label: "Video",
		keys: [
			"video.freeze_pct",
			"video.max_freeze_ms",
			"video.cadence_jitter_ms",
			"video.unreadable_frames",
			"video.frames_received_pct",
			"video.effective_fps",
			"video.vmaf.mean",
			"video.vmaf.p05",
			"link.bitrate_bps",
			"link.offered_bitrate_bps",
			"video.latency_ms.p50",
			"video.latency_ms.p95",
			"video.latency_ms.p99",
			"video.recovery.time_to_720p_ms",
			"video.recovery.time_to_latency_ms",
		],
	},
	{
		label: "Audio",
		keys: [
			"audio.audio_coverage_pct",
			"audio.silence_pct",
			"audio.underruns",
			"audio.visqol_mos",
			"audio.clicks",
			"audio.buzz_ms",
			"audio.true_peak_dbtp",
			"audio.clipped_samples",
			"audio.loudness_lufs",
			"audio.dnsmos_sig",
			"audio.dnsmos_bak",
			"audio.dnsmos_ovr",
			"audio.latency_ms.p50",
			"audio.latency_ms.p95",
			"audio.latency_ms.p99",
		],
	},
	{
		label: "Lip sync and cold start",
		keys: [
			"av_sync.lip_sync_ms.p05",
			"av_sync.lip_sync_ms.p50",
			"av_sync.lip_sync_ms.p95",
			"av_sync.lip_sync_ms.abs_p95",
			"av_sync.lip_sync_ms.p99",
			"av_sync.within_10ms_pct",
			"av_sync.within_45ms_pct",
			"startup.time_to_first_frame_ms",
			"startup.time_to_720p_ms",
			"startup.time_to_first_audio_ms",
		],
	},
	resources("sender", "receiver", "server"),
];

/** A stationary link has no recovery to measure. */
export function tables(scenario: Scenario) {
	return TABLES.map((table) => ({
		...table,
		keys: table.keys.filter((key) => scenario.metrics.includes(key)),
	})).filter((table) => table.keys.length);
}

/** Retained runs can predate a table or individual metrics in it. */
export function tablesFor(run: AnyRun, tables = TABLES) {
	return tables
		.map((table) => ({
			...table,
			keys: table.keys.filter((key) => run.metrics[key]),
		}))
		.filter((table) => table.keys.length);
}

export const MODES = {
	sender: {
		label: "Sending",
		about: "The impaired client sends. Its uplink carries the media.",
	},
	receiver: {
		label: "Receiving",
		about: "The impaired client receives. Its downlink carries the media.",
	},
} as const;

/** Why a stack has no second direction. */
export const ONCE =
	"The limited direction always carries the media, and both ends run the same program, so swapping them would repeat the test.";

const SERVED = ["sfu", "relay"];

/** What a stack speaks, in the order every page lists them. Each has one color, which global.css sets by `data-protocol`. */
export const PROTOCOLS = { webrtc: "WebRTC", moq: "MoQ", websocket: "WebSocket" } as const;
export type Protocol = keyof typeof PROTOCOLS;
const CARRIERS: Record<string, Protocol> = {
	"webrtc-udp": "webrtc",
	quic: "moq",
	webtransport: "moq",
	websocket: "websocket",
};

export function protocol({ transport }: Pick<Adapter, "transport">): Protocol {
	const found = CARRIERS[transport];
	if (!found) throw new Error(`no protocol is known for the transport ${transport}`);
	return found;
}

/** Name a stack where its protocol and path are already said. */
export function short({ label }: Pick<Adapter, "label">): string {
	return label
		.replace(/\b(WebRTC|MoQ|WebSocket|Direct|Relay|SFU|P2P)\b/g, "")
		.replace(/\s+/g, " ")
		.trim();
}

/** Rows by protocol, then by whether a server sits between, each in alphabetical order. */
export function rows<A extends Adapter>(run: {
	adapters: Record<string, A>;
}): { label: string; protocol: Protocol; served: boolean; adapters: (A & { id: string })[] }[] {
	const all = Object.entries(run.adapters)
		.map(([id, adapter]) => ({ id, ...adapter }))
		.sort((a, b) => a.label.localeCompare(b.label, "en", { sensitivity: "base" }));
	return (Object.keys(PROTOCOLS) as Protocol[])
		.flatMap((id) =>
			[false, true].map((served) => ({
				label: `${PROTOCOLS[id]}, ${served ? "through a server" : "direct"}`,
				protocol: id,
				served,
				adapters: all.filter((row) => protocol(row) === id && SERVED.includes(row.topology) === served),
			})),
		)
		.filter((group) => group.adapters.length);
}

/** Format a bit rate. */
export function rate(bits: number): string {
	return bits >= 1e6 ? `${bits / 1e6} Mbps` : `${bits / 1e3} kbps`;
}

/** The direction that carries the media, which is the same link either way round. */
export function media(scenario: Scenario): Link {
	return scenario.links.sender.up;
}

/** Whether a link does anything to what crosses it. */
export function limited(link: Link): boolean {
	return Boolean(link.bits_per_second || link.delay_ms || link.loss_pct);
}

/**
 * Say what the bitrate of a client that sends to a server paid for: how many sizes it sent at once, and the one that
 * was mostly on the viewer's screen while scored. Nowhere else does more than one size cross the measured link.
 */
export function copies(cell: Cell, mode: Mode): string[] {
	if (cell.status !== "ok" || mode !== "sender") return [];
	const seeds = Object.values(cell.seeds);
	const sent = seeds.flatMap(({ layers }) => (layers ? [layers.filter((layer) => layer.frames_sent > 0).length] : []));
	if (!sent.length) return [];
	const [low, high] = [Math.min(...sent), Math.max(...sent)];
	const shown = new Map<string, number>();
	for (const { resolutions } of seeds)
		for (const [size, frames] of Object.entries(resolutions)) shown.set(size, (shown.get(size) ?? 0) + frames);
	const [most] = [...shown].sort(([, a], [, b]) => b - a);
	return [
		`${low === high ? low : `${low} to ${high}`} ${high === 1 ? "size" : "sizes"} sent`,
		...(most ? [`${most[0].split("x")[1]}p watched`] : []),
	];
}

/** Say what a link does in a few short facts. */
export function facts(link: Omit<Link, "steps"> & { steps: { bits_per_second: number | null }[] }): string[] {
	const found = [];
	const rates = [link, ...link.steps].flatMap(({ bits_per_second: bits }) => (bits ? [rate(bits)] : []));
	if (rates.length) found.push(rates.filter((text, i) => text !== rates[i - 1]).join(" \u2192 "));
	if (link.queue_ms) found.push(`${link.queue_ms >= 1000 ? `${link.queue_ms / 1000} s` : `${link.queue_ms} ms`} queue`);
	if (link.delay_ms) found.push(`${link.delay_ms} ms each way`);
	if (link.jitter_ms) found.push(`${link.jitter_ms} ms jitter`);
	if (link.loss_pct) found.push(`${link.loss_pct}% loss`);
	if (link.batch) found.push(`${link.batch.count}-packet grants`);
	return found.length ? found : ["No limit, delay or loss"];
}

/** Format a latency budget as short facts, when a scenario sets min or max bounds. */
export function budgetFacts(scenario: Pick<Scenario, "min_latency_ms" | "max_latency_ms">): string[] {
	const ms = (value: number) => (value >= 1000 ? `${value / 1000} s` : `${value} ms`);
	const { min_latency_ms: floor, max_latency_ms: cap } = scenario;
	if (floor != null && cap != null) {
		return floor === cap ? [`${ms(floor)} playout budget`] : [`${ms(floor)} floor, ${ms(cap)} ceiling`];
	}
	if (floor != null) return [`${ms(floor)} floor`];
	if (cap != null) return [`${ms(cap)} ceiling`];
	return [];
}

/** Return the A/V disclosure notes relevant to a suite, metric set, or adapter. */
export function avNotes(run: Run, suite?: string, metrics?: string[], adapter?: string): Note[] {
	return (run.notes ?? []).filter(
		(note) =>
			(!suite || !note.suites || note.suites.includes(suite)) &&
			(!metrics || !note.metrics || note.metrics.some((key) => metrics.includes(key))) &&
			(!adapter || !note.adapters || note.adapters.includes(adapter)),
	);
}

/** Format a run's start as a date. */
export function day(run: Pick<AnyRun, "started_at">): string {
	return new Date(run.started_at).toLocaleDateString("en-US", {
		year: "numeric",
		month: "short",
		day: "numeric",
		timeZone: "UTC",
	});
}
