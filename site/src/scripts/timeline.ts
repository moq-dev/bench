// Draws a seed's timeline: what the link could carry, and what reached the viewer.

import {
	finish,
	holds,
	type Interval,
	isolated,
	parse,
	type Row,
	type Span,
	seconds,
	sizes,
	wire,
} from "@/lib/timeline";
import { get } from "./load";
import { type Drawing, scrubber, type Timeline } from "./scrubber";
import { drawing, ms, nice, node, size } from "./svg";

interface Config {
	direction: "up" | "down";
	warmup: number;
	duration: number;
	/** Capacity from each moment, empty when the link has no limit. */
	steps: { at: number; bits: number; label: string }[];
}

const LEFT = 52;
const RIGHT = 16;

const signed = (value: number | null) =>
	value === null ? "none" : `${Math.round(value) > 0 ? "+" : ""}${ms(value)}`.replace("-", "\u2212");
const clock = (at: number) => `${at < 0 ? "\u2212" : ""}${Math.abs(at).toFixed(2)} s`;
export function draw(
	width: number,
	rows: Row[],
	still: Span[],
	start: number,
	end: number,
	steps: Config["steps"],
	samples: Interval[],
): Drawing {
	const x = (at: number) => LEFT + ((at - start) / (end - start)) * (width - LEFT - RIGHT);
	const fresh = rows.filter((row) => row.fresh);

	const svg = drawing();
	let y = 22;
	node(svg, "text", { x: x(0) + 6, y: 13, class: "strong" }, "Scored");
	node(svg, "text", { x: LEFT, y: 13 }, width < 520 ? "Warmup" : "Warmup, not scored");

	const title = (text: string) => {
		node(svg, "text", { x: LEFT, y: y + 12, class: "strong" }, text);
		y += 20;
	};
	const label = (text: string, at: number) => node(svg, "text", { x: LEFT - 8, y: at + 4, "text-anchor": "end" }, text);

	title(steps.length ? "Throughput and capacity" : "Throughput");
	{
		const height = 88;
		const top = Math.max(1, ...steps.map((step) => step.bits), ...samples.map((sample) => sample.bps));
		const level = (bits: number) => y + height - (bits / top) * (height - 8);
		label((top / 1e6).toFixed(2), level(top));
		label("Mbps", level(top / 2));
		label("0", level(0));
		if (steps.length) {
			const line = steps.map((step, i) => `${i ? `H${x(step.at)}V` : `M${x(start)} `}${level(step.bits)}`).join("");
			node(svg, "path", { class: "capacity-fill", d: `${line}H${x(end)}V${y + height}H${x(start)}Z` });
			node(svg, "path", { class: "capacity-line", d: `${line}H${x(end)}` });
		}
		const line = samples.map(({ from, to, bps }) => `M${x(from)} ${level(bps)}H${x(to)}`).join("");
		node(svg, "path", { class: "series throughput", d: line });
		y += height + 5;
		label("Drops", y + 5);
		for (const { from, to, drops } of samples) {
			if (drops) node(svg, "path", { class: "drop-tick", d: `M${x((from + to) / 2)} ${y}v10` });
		}
		y += 22;
	}

	/** Draw lines that break wherever the picture stood still for long or nothing matched. */
	const plot = (key: "video" | "audio" | "sync", at: (value: number) => number, name: string) => {
		let path = "";
		let pen: number | undefined;
		for (const [i, row] of fresh.entries()) {
			const value = row[key];
			if (value === null) {
				pen = undefined;
				continue;
			}
			const next = fresh[i + 1];
			const point = isolated(pen, row.at, next?.[key] === null ? undefined : next?.at);
			const move = pen === undefined || row.at - pen >= 0.25;
			path += `${move ? "M" : "L"}${x(row.at).toFixed(1)} ${at(value).toFixed(1)}`;
			if (point)
				node(svg, "circle", {
					class: `dot ${name}`,
					cx: x(row.at).toFixed(1),
					cy: at(value).toFixed(1),
					r: 2.5,
				});
			pen = row.at;
		}
		node(svg, "path", { class: `series ${name}`, d: path });
	};
	const grid = (
		from: number,
		to: number,
		step: number,
		at: (value: number) => number,
		text: (value: number) => string,
	) => {
		for (let value = Math.ceil(from / step) * step; value <= to + 1e-9; value += step) {
			node(svg, "path", { class: value === 0 ? "axis" : "grid", d: `M${LEFT} ${at(value)}H${width - RIGHT}` });
			label(text(value), at(value));
		}
	};

	title("Delay");
	{
		const height = 170;
		const highest = Math.max(100, ...fresh.flatMap((row) => [row.video ?? 0, row.audio ?? 0]));
		const step = nice(highest);
		const top = Math.ceil(highest / step) * step;
		const base = y + height;
		const at = (value: number) => base - (value / top) * height;
		grid(0, top, step, at, (value) => (top >= 1000 ? `${value / 1000} s` : `${value} ms`));
		plot("audio", at, "audio");
		plot("video", at, "video");
		y = base + 16;
	}

	title("Sound behind or ahead of picture");
	{
		const height = 84;
		const reach = Math.max(60, ...fresh.map((row) => Math.abs(row.sync ?? 0)));
		const at = (value: number) => y + height / 2 - (value / reach) * (height / 2);
		node(svg, "rect", { class: "band", x: LEFT, y: at(45), width: width - LEFT - RIGHT, height: at(-45) - at(45) });
		node(svg, "path", { class: "axis", d: `M${LEFT} ${at(0)}H${width - RIGHT}` });
		label("late", at(reach) + 6);
		label("0", at(0));
		label("early", at(-reach) - 6);
		plot("sync", at, "video");
		y += height + 16;
	}

	title("Picture frozen");
	node(svg, "rect", { class: "lane", x: LEFT, y, width: width - LEFT - RIGHT, height: 14 });
	for (const { from, to } of still)
		node(svg, "rect", { class: "frozen", x: x(from), y, width: x(to) - x(from), height: 14 });
	y += 30;

	title("Picture size");
	for (const { from, to, size: shown, height } of sizes(rows, end)) {
		node(svg, "rect", {
			class: height >= 720 ? "size-2" : height >= 360 ? "size-1" : "size-0",
			x: x(from),
			y,
			width: Math.max(1, x(to) - x(from) - 1),
			height: 18,
		});
		if (x(to) - x(from) > 74)
			node(
				svg,
				"text",
				{ class: height >= 720 ? "on-2" : height >= 360 ? "on-1" : "on-0", x: x(from) + 6, y: y + 13 },
				shown,
			);
	}
	y += 24;

	const every = [1, 2, 5, 10, 20].find((step) => ((end - start) / step) * 44 < width - LEFT) ?? 20;
	for (let at = Math.ceil(start / every) * every; at <= end; at += every) {
		node(svg, "path", { class: "axis", d: `M${x(at)} ${y}v5` });
		node(svg, "text", { x: x(at), y: y + 19, "text-anchor": "middle" }, `${at < 0 ? "\u2212" : ""}${Math.abs(at)} s`);
	}
	const shade = node(svg, "rect", { class: "warmup", x: LEFT, y: 18, width: x(0) - LEFT, height: y - 18 });
	svg.prepend(shade);
	node(svg, "path", { class: "start", d: `M${x(0)} 4V${y}` });
	const cross = node(svg, "path", { class: "cross", d: `M0 18V${y}`, visibility: "hidden" });

	size(svg, width, y + 24);
	return { svg, x, cross, start, end };
}

async function read(file: Response, config: Config): Promise<Timeline> {
	const [frames, counters] = await Promise.all([
		file.text(),
		get(new URL("wire_series.jsonl", file.url)).then((response) => response.text()),
	]);
	const all = parse(frames, config.warmup);
	const samples = wire(counters, config.warmup, config.direction);
	const mbps = (bits: number) => `${(bits / 1e6).toFixed(2)} Mbps`;
	// The player keeps repeating the last picture after scoring ends.
	const last = finish(all, config.duration);
	const rows = all.filter((row) => row.at <= last);
	const [start, end] = [-config.warmup, Math.max(finish(rows, config.duration), samples[samples.length - 1].to)];
	const still = holds(rows, start, end);
	return {
		at: rows.length ? rows.map((row) => row.at) : samples.map((sample) => sample.from),
		draw: (width) => draw(width, rows, still, start, end, config.steps, samples),
		describe: (index) => {
			const row = rows[index];
			const sample = row ? samples.find(({ from, to }) => from <= row.at && row.at < to) : samples[index];
			const measured = sample ? [`Sent ${mbps(sample.bps)}`, `Drops ${sample.drops}`] : [];
			if (!row) return [clock(samples[index].from), "No picture", ...measured];
			const rate = config.steps.findLast((step) => step.at <= Math.max(0, row.at))?.label;
			const hold = still.find(({ from, to }) => row.at > from && row.at < to);
			return [
				`${clock(row.at)}${row.at < 0 ? ", warmup" : ""}`,
				`Video ${ms(row.video)}`,
				`Audio ${ms(row.audio)}`,
				`Lip sync ${signed(row.sync)}`,
				hold ? `Frozen for ${ms(1000 * (row.at - hold.from))}` : `Picture ${row.size}`,
				...(rate ? [`Capacity ${rate}`] : []),
				...measured,
			];
		},
		table: {
			head: ["Second", "New frames", "Video delay", "Audio delay", "Lip sync", "Frozen", "Size", "Throughput", "Drops"],
			rows: seconds(rows, start, end).map((found) => {
				const intervals = samples.filter(({ from }) => found.at <= from && from < found.at + 1);
				const elapsed = intervals.reduce((sum, part) => sum + part.to - part.from, 0);
				const bits = intervals.reduce((sum, part) => sum + part.bps * (part.to - part.from), 0);
				return [
					`${`${found.at}`.replace("-", "\u2212")}${found.at < 0 ? " (warmup)" : ""}`,
					`${found.frames}`,
					ms(found.video),
					ms(found.audio),
					signed(found.sync),
					`${Math.round(1000 * found.frozen)} ms`,
					found.size || "none",
					elapsed ? mbps(bits / elapsed) : "—",
					elapsed ? String(intervals.reduce((sum, part) => sum + part.drops, 0)) : "—",
				];
			}),
		},
	};
}

/** Find the last frame shown by a moment. */
function nearest(at: number[], moment: number) {
	const after = at.findIndex((each) => each > moment);
	return after < 0 ? at.length - 1 : after - 1;
}

if (typeof document !== "undefined")
	for (const root of document.querySelectorAll<HTMLElement>(".timeline"))
		scrubber<Config>(root, { read, nearest, page: 1, lead: ({ warmup }) => warmup });
