// Draws how late each moment of a turn reached the other end, or that it never did.

import { type Band, made, parse, parts, spans, type Tick } from "@/lib/voice/delay";
import { get } from "./load";
import { type Drawing, scrubber, type Timeline } from "./scrubber";
import { drawing, ms, nice, node, size } from "./svg";

interface Config {
	/** How long the turn lasts, if anything measured it. */
	seconds: number | null;
	/** What the test does to the line that carries the turn, and when. */
	bands: Band[];
	seedBands?: Record<string, Band[]>;
	/** Whether the turn is the agent's reply, which most agents send faster than it plays. */
	reply: boolean;
}

const [LEFT, RIGHT, TOP, PLOT, LANE] = [52, 10, 22, 190, 14];

function draw(width: number, ticks: Tick[], bands: Band[]): Drawing {
	const end = ticks.length / 100;
	const x = (at: number) => LEFT + (at / end) * (width - LEFT - RIGHT);
	const highest = Math.max(100, ...ticks.map(({ delay }) => delay ?? 0));
	const step = nice(highest);
	const top = Math.ceil(highest / step) * step;
	const base = TOP + PLOT;
	const y = (value: number) => base - (value / top) * PLOT;
	const svg = drawing();
	for (const band of bands.filter(({ from }) => from < end)) {
		const [from, to] = [x(band.from), x(Math.min(end, band.to ?? end))];
		node(svg, "rect", { class: "band", x: from, y: TOP, width: Math.max(1.5, to - from), height: PLOT + 18 + LANE });
		const right = from > width * 0.7;
		node(
			svg,
			"text",
			{ x: right ? to : from, y: 14, class: "strong", "text-anchor": right ? "end" : "start" },
			band.label,
		);
	}
	for (let value = 0; value <= top + 1e-9; value += step) {
		node(svg, "path", { class: value ? "grid" : "axis", d: `M${LEFT} ${y(value)}H${width - RIGHT}` });
		node(
			svg,
			"text",
			{ x: LEFT - 8, y: y(value) + 4, "text-anchor": "end" },
			top >= 1000 ? `${value / 1000} s` : `${value} ms`,
		);
	}
	let path = "";
	ticks.forEach(({ at, delay }, i) => {
		if (delay !== null)
			path += `${ticks[i - 1]?.delay == null ? "M" : "L"}${x(at).toFixed(1)} ${y(delay).toFixed(1)}h1`;
	});
	node(svg, "path", { class: "series", d: path });
	const lane = base + 18;
	node(svg, "rect", { class: "lane", x: LEFT, y: lane, width: width - LEFT - RIGHT, height: LANE });
	node(svg, "text", { x: LEFT - 8, y: lane + 11, "text-anchor": "end" }, "Lost");
	for (const { from, to } of spans(ticks, true))
		node(svg, "rect", { class: "lost", x: x(from), y: lane, width: Math.max(1, x(to) - x(from)), height: LANE });
	const foot = lane + LANE;
	for (let at = 0; at <= end; at++) {
		node(svg, "path", { class: "axis", d: `M${x(at)} ${foot}v5` });
		node(svg, "text", { x: x(at), y: foot + 19, "text-anchor": at ? "middle" : "start" }, `${at} s`);
	}
	const cross = node(svg, "path", { class: "cross", d: `M0 ${TOP}V${foot}`, visibility: "hidden" });
	size(svg, width, foot + 24);
	return { svg, x, cross, start: 0, end };
}

/** Read one seed's timeline, and which part of the turn each band hit. */
async function read(file: Response, { seconds, bands: clock, seedBands, reply }: Config): Promise<Timeline> {
	const [log, adapter] = await Promise.all([
		file.text(),
		reply ? get(new URL("adapter.json", file.url)).then((response) => response.json()) : null,
	]);
	const ticks = parse(log, seconds);
	const seed = document.querySelector<HTMLInputElement>("input[name=seed]:checked")?.value;
	const schedule = seedBands?.[seed ?? ""] ?? clock;
	const bands = adapter ? made(schedule, adapter.agent.tts_handoff_ms, ticks) : schedule;
	return {
		at: ticks.map(({ at }) => at),
		draw: (width) => draw(width, ticks, bands),
		describe: (index) => {
			const { at, delay } = ticks[index];
			const band = bands.find(({ from, to }) => at >= from && (to === null || at < to));
			return [
				delay === null ? "Never arrived" : `${ms(delay)} late`,
				`Said at ${at.toFixed(2)} s`,
				...(band ? [band.label] : []),
			];
		},
		table: {
			head: ["Moment said", "Arrived", "Least delay", "Most delay"],
			rows: parts(ticks).map(({ at, arrived, low, high }) => [
				`${at.toFixed(1)} s`,
				`${Math.round(100 * arrived)}%`,
				ms(low),
				ms(high),
			]),
		},
	};
}

for (const root of document.querySelectorAll<HTMLElement>(".delay"))
	scrubber<Config>(root, { read, nearest: (_, moment) => Math.round(100 * moment), page: 0.5, lead: () => 0 });
