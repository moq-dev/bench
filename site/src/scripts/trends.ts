// Draws one small chart per transport, all on the same scale and in its protocol's color.

import type { Metric, Mode } from "@/lib/data";
import { absent, between, format, GAPS } from "@/lib/readout";
import { type History, lanes, type Mark, type Point, segments, strokes, versionTransitions } from "@/lib/trend";
import { get, keep, why } from "./load";
import { drawing, node } from "./svg";

const WIDTH = 330;
const LEFT = 54;
// Room for the title above the highest grid line and its label.
const HEAD = 28;
const RIGHT = 16;

const root = document.querySelector<HTMLElement>(".trends");
const form = root?.querySelector("form");
const panels = root?.querySelector<HTMLElement>(".panels");
const note = root?.querySelector<HTMLElement>(".note");
const pins = root?.querySelector<HTMLElement>(".pins");
const twin = root?.querySelector<HTMLElement>(".twin");
if (!root || !form || !panels || !note || !twin || !pins) throw new Error("the trends markup changed");
const config: {
	base: string;
	metrics: Record<string, Metric>;
	adapters: { id: string; label: string; protocol: string }[];
} = JSON.parse(root.querySelector("script")?.textContent ?? "");
const histories = keep<History>(async (network) => (await get(`${config.base}${network}.json`)).json());
let turn = 0;

/** Say one value with its spread. */
function say(key: string, mark: Mark | undefined): string {
	const metric = config.metrics[key];
	if (mark === undefined) return "not measured";
	if (!mark) return absent(key);
	return `${format(mark[0], metric)} (${between(mark[1], mark[2], metric)})`;
}

const date = (at: string) =>
	new Date(at).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

/** One scale per metric, shared by every transport. */
function domain(all: Point[][], key: string): [number, number] {
	const metric = config.metrics[key];
	const seen = all.flat().flatMap((point) => point.values[key]?.slice(1) ?? []) as number[];
	if (!seen.length) return metric.scale ?? [0, 1];
	if (metric.better === "zero") {
		const reach = Math.max(1, ...seen.map(Math.abs));
		return [-reach, reach];
	}
	const [low, high] = [Math.min(...seen), Math.max(...seen)];
	if (low < 0) return [Math.floor(low), Math.max(0, Math.ceil(high))];
	if (metric.better === "lower" || !metric.scale) {
		const power = 10 ** Math.floor(Math.log10(high || 1));
		return [0, power * ([1, 2, 5].find((step) => step * power >= high) ?? 10)];
	}
	// Start at a round tenth of the metric's own scale.
	const [bottom, top] = metric.scale;
	const step = (top - bottom) / 10;
	return [bottom + step * Math.min(9, Math.floor((low - bottom) / step)), top];
}

interface Row {
	label: string;
	protocol: string;
	points: Point[];
	changes: ReturnType<typeof versionTransitions>;
}

function draw({ points, changes }: Row, keys: string[], domains: [number, number][]): SVGSVGElement {
	const svg = drawing();
	const times = points.map((point) => Date.parse(point.at));
	const [first, last] = [Math.min(...times), Math.max(...times)];
	const x = (point: Point) =>
		first === last
			? (LEFT + WIDTH - RIGHT) / 2
			: LEFT + 12 + ((Date.parse(point.at) - first) / (last - first)) * (WIDTH - RIGHT - LEFT - 24);
	const split = segments(points);
	let y = 6;
	keys.forEach((key, lane) => {
		const metric = config.metrics[key];
		const height = lane ? 34 : 96;
		const [low, high] = domains[lane];
		const at = (value: number) => y + HEAD + height - ((value - low) / (high - low)) * height;
		const newest = points.at(-1);
		node(svg, "text", { x: 0, y: y + 12 }, metric.label);
		node(
			svg,
			"text",
			{ x: WIDTH - RIGHT, y: y + 12, class: "now", "text-anchor": "end" },
			newest?.gap ? GAPS[newest.gap] : say(key, newest?.values[key]).split(" (")[0],
		);
		for (const value of [low, high]) {
			node(svg, "path", { class: "grid", d: `M${LEFT} ${at(value)}H${WIDTH - RIGHT}` });
			node(
				svg,
				"text",
				{ x: LEFT - 6, y: at(value) + 4, "text-anchor": "end" },
				format(value, metric, metric.unit !== "MOS"),
			);
		}
		for (const stroke of split.flatMap((segment) => strokes(segment, key))) {
			if (stroke.length > 1) {
				const top = stroke.map(({ point, mark }) => `${x(point)} ${at(mark[2])}`);
				const bottom = stroke.map(({ point, mark }) => `${x(point)} ${at(mark[1])}`).reverse();
				node(svg, "path", { class: "range", d: `M${[...top, ...bottom].join("L")}Z` });
				node(svg, "path", {
					class: "median",
					d: `M${stroke.map(({ point, mark }) => `${x(point)} ${at(mark[0])}`).join("L")}`,
				});
			}
			for (const { point, mark } of stroke) {
				node(svg, "path", { class: "bar", d: `M${x(point)} ${at(mark[1])}V${at(mark[2])}` });
				node(svg, "circle", { class: "dot", cx: x(point), cy: at(mark[0]), r: 4.5 });
			}
		}
		for (const point of points.filter((found) => !found.values[key])) {
			const [cx, cy] = [x(point), y + HEAD + height / 2];
			node(svg, "path", { class: "lost", d: `M${cx - 4} ${cy - 4}l8 8m0 -8l-8 8` });
		}
		y += HEAD + height + 12;
	});
	const bottom = y - 6;
	// Give pin changes their own strip below the date and epoch labels.
	const base = bottom + (split.length > 1 ? 36 : 20);
	// Fit labels from newest to oldest. Keep the tick and hover details even if labels collide.
	let right = WIDTH;
	for (const [point, { names }] of [...changes].reverse()) {
		const cx = x(point);
		node(svg, "path", { class: "version", d: `M${cx} ${bottom - 6}v8 M${cx} ${base}v6` });
		const label = names.join(", ");
		// A 12px monospace label uses about 7px per glyph, fixed here with SVG textLength.
		const width = label.length * 7;
		const left = Math.max(0, Math.min(cx - width / 2, WIDTH - width));
		if (left + width <= right) {
			node(svg, "text", { x: left, y: base + 18, "font-family": "monospace", textLength: width }, label);
			right = left - 7;
		}
	}
	const height = base + (changes.size ? 22 : 0);
	for (const [i, segment] of split.entries()) {
		if (!i) continue;
		const middle = (x(split[i - 1].at(-1) as Point) + x(segment[0])) / 2;
		node(svg, "path", { class: "edge", d: `M${middle} ${HEAD + 6}V${bottom + 18}` });
		node(
			svg,
			"text",
			{ x: middle, y: bottom + 30, "text-anchor": "middle" },
			`epoch ${segment[0].epoch}, schema ${segment[0].schema_version}`,
		);
	}
	points.forEach((point, i) => {
		const [left, right] = [
			i ? (x(points[i - 1]) + x(point)) / 2 : LEFT,
			i < points.length - 1 ? (x(point) + x(points[i + 1])) / 2 : WIDTH - RIGHT,
		];
		const lines = point.gap
			? [GAPS[point.gap]]
			: keys.map((key) => `${config.metrics[key].label}: ${say(key, point.values[key])}`);
		lines.push(...(changes.get(point)?.lines ?? []));
		node(svg, "rect", {
			class: "hit",
			x: left,
			y: 20,
			width: right - left,
			height: height - 20,
			"data-tip": `${date(point.at)}, epoch ${point.epoch}, schema ${point.schema_version}`,
			"data-lines": lines.join("|"),
		});
	});
	const ends = points.length > 1 ? [points[0], points.at(-1) as Point] : points;
	ends.forEach((point, i) => {
		node(
			svg,
			"text",
			{ x: x(point), y: bottom + 14, "text-anchor": ends.length === 1 ? "middle" : i ? "end" : "start" },
			date(point.at),
		);
	});
	svg.setAttribute("viewBox", `0 0 ${WIDTH} ${height}`);
	return svg;
}

function table(rows: Row[], keys: string[]): HTMLTableElement {
	const made = document.createElement("table");
	made.className = "numbers";
	const runs = [...new Map(rows.flatMap(({ points }) => points).map((point) => [point.run_id, point])).values()].sort(
		(a, b) => a.at.localeCompare(b.at),
	);
	const cell = (row: HTMLTableRowElement, tag: "th" | "td", lines: string[], scope?: string) => {
		const found = document.createElement(tag);
		if (scope) found.setAttribute("scope", scope);
		lines.forEach((text, i) => {
			const line = document.createElement(i ? "small" : "span");
			line.textContent = text;
			found.append(line);
		});
		row.append(found);
	};
	const head = made.createTHead().insertRow();
	cell(head, "th", ["Stack"], "col");
	for (const run of runs) cell(head, "th", [date(run.at), `epoch ${run.epoch}, schema ${run.schema_version}`], "col");
	const body = made.createTBody();
	for (const { label, points, changes } of rows) {
		const row = body.insertRow();
		cell(row, "th", [label], "row");
		for (const run of runs) {
			const point = points.find((found) => found.run_id === run.run_id);
			if (!point) {
				cell(row, "td", [GAPS.missing]);
				continue;
			}
			const lines = point.gap
				? [GAPS[point.gap]]
				: keys.map((key, i) =>
						i ? `${config.metrics[key].label}: ${say(key, point.values[key])}` : say(key, point.values[key]),
					);
			cell(row, "td", [...lines, ...(changes.get(point)?.lines ?? [])]);
		}
	}
	return made;
}

// Voice has one direction, so it has no picker for that.
const pickers = [...form.querySelectorAll("select")];
const pick = (name: string) => pickers.find((found) => found.name === name)?.value;

async function update() {
	if (!panels || !note || !twin || !pins) return;
	const mine = ++turn;
	const [metric = "", network = "", mode = "sender"] = ["metric", "network", "mode"].map(pick);
	note.textContent = config.metrics[metric].about;
	try {
		const history = (await histories(network))[mode as Mode];
		if (mine !== turn) return;
		const rows = config.adapters
			.filter(({ id }) => history[id])
			.map(({ id, ...adapter }) => ({ ...adapter, points: history[id], changes: versionTransitions(history[id]) }));
		const keys = lanes(config.metrics, metric);
		const domains = keys.map((key) =>
			domain(
				rows.map(({ points }) => points),
				key,
			),
		);
		panels.replaceChildren(
			...rows.map((row) => {
				const figure = document.createElement("figure");
				const caption = document.createElement("figcaption");
				caption.textContent = row.label;
				figure.className = "card";
				figure.dataset.protocol = row.protocol;
				figure.append(caption, draw(row, keys, domains));
				return figure;
			}),
		);
		pins.hidden = !rows.some((row) => row.changes.size);
		twin.replaceChildren(table(rows, keys));
		// A metric that this network is not scored on is in no run at all.
		if (!rows.some(({ points }) => points.some((point) => point.gap || metric in point.values)))
			note.textContent += " This network is not scored on it.";
		else if (rows.length < config.adapters.length)
			note.textContent += rows.length ? " Stacks with no such row are left out." : " Nothing runs this way.";
	} catch (error) {
		if (mine === turn) note.textContent = `The history did not load (${why(error)}). Change a choice to retry.`;
	}
}

const asked = new URLSearchParams(location.search);
for (const picker of pickers) {
	const value = asked.get(picker.name);
	if (value && [...picker.options].some((option) => option.value === value)) picker.value = value;
}
form.addEventListener("submit", (event) => event.preventDefault());
form.addEventListener("change", () => {
	const chosen = new URLSearchParams(pickers.map(({ name, value }) => [name, value]));
	window.history.replaceState(null, "", `?${chosen}`);
	update();
});
update();
