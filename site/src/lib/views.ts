// The questions a reader can ask of the matrix, and how a run's rows are named and ordered.

import type { Adapter, AnyRun, Cell, Link, Mode, Scenario } from "./data";

export interface View {
	id: string;
	label: string;
	/** The metric that sets the color. */
	key: string;
	/** Context printed under it, besides whatever the metric itself requires. */
	also: string[];
}

/** Freezes come first because every cell has them, even one where nothing arrived. */
export const VIEWS: View[] = [
	{ id: "freeze", label: "Frozen picture", key: "video.freeze_pct", also: ["video.max_freeze_ms"] },
	{ id: "frames", label: "Frames received", key: "video.frames_received_pct", also: ["video.effective_fps"] },
	{ id: "picture", label: "Picture quality", key: "video.vmaf.mean", also: [] },
	{ id: "video-delay", label: "Video delay", key: "video.latency_ms.p95", also: ["video.latency_ms.p50"] },
	{ id: "sound", label: "Sound received", key: "audio.audio_coverage_pct", also: ["audio.silence_pct"] },
	{ id: "voice", label: "Voice quality", key: "audio.visqol_mos", also: [] },
	{ id: "audio-delay", label: "Audio delay", key: "audio.latency_ms.p95", also: ["audio.latency_ms.p50"] },
	{ id: "sync", label: "Lip sync", key: "av_sync.lip_sync_ms.p50", also: ["av_sync.within_45ms_pct"] },
	{
		id: "startup",
		label: "Time to 720p",
		key: "startup.time_to_720p_ms",
		also: ["startup.time_to_first_frame_ms", "startup.time_to_first_audio_ms"],
	},
];

/** Tables on a scenario page. */
export const TABLES = [
	{
		label: "Video",
		keys: [
			"video.freeze_pct",
			"video.max_freeze_ms",
			"video.frames_received_pct",
			"video.effective_fps",
			"video.vmaf.mean",
			"video.vmaf.p05",
			"link.bitrate_bps",
			"video.latency_ms.p50",
			"video.latency_ms.p95",
		],
	},
	{
		label: "Audio",
		keys: [
			"audio.audio_coverage_pct",
			"audio.silence_pct",
			"audio.underruns",
			"audio.visqol_mos",
			"audio.latency_ms.p50",
			"audio.latency_ms.p95",
		],
	},
	{
		label: "Lip sync and cold start",
		keys: [
			"av_sync.lip_sync_ms.p50",
			"av_sync.lip_sync_ms.p95",
			"av_sync.within_10ms_pct",
			"av_sync.within_45ms_pct",
			"startup.time_to_first_frame_ms",
			"startup.time_to_720p_ms",
			"startup.time_to_first_audio_ms",
		],
	},
];

export const MODES = {
	sender: { label: "Sending", about: "The impaired client sends. Its uplink carries the media." },
	receiver: { label: "Receiving", about: "The impaired client receives. Its downlink carries the media." },
} as const;

/** Why a stack has no second direction. */
export const ONCE =
	"The limited direction always carries the media, and both ends run the same program, so swapping them would repeat the test.";

const SERVED = ["sfu", "relay"];

/** Rows that share a path shape, each in alphabetical order. Nobody gets a better seat. */
export function rows<A extends Adapter>(run: {
	adapters: Record<string, A>;
}): { label: string; adapters: (A & { id: string })[] }[] {
	const all = Object.entries(run.adapters)
		.map(([id, adapter]) => ({ id, ...adapter }))
		.sort((a, b) => a.label.localeCompare(b.label, "en", { sensitivity: "base" }));
	return [
		{ label: "Direct", adapters: all.filter((row) => !SERVED.includes(row.topology)) },
		{ label: "Through a server", adapters: all.filter((row) => SERVED.includes(row.topology)) },
	];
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

/** Format a run's start as a date. */
export function day(run: Pick<AnyRun, "started_at">): string {
	return new Date(run.started_at).toLocaleDateString("en-US", {
		year: "numeric",
		month: "short",
		day: "numeric",
		timeZone: "UTC",
	});
}
