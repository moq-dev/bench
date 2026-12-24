// Draws one small chart per transport, all on the same scale and in the same color.

import type { Metric, Mode } from "@/lib/data";
import { absent, format, GAPS } from "@/lib/readout";
import { type History, lanes, type Mark, type Point, segments, strokes } from "@/lib/trend";

const SVG = "http://www.w3.org/2000/svg";
const WIDTH = 380;
const LEFT = 54;
// Room for the title above the highest grid line and its label.
const HEAD = 28;
const RIGHT = 16;

const root = document.querySelector<HTMLElement>(".trends");
const form = root?.querySelector("form");
const panels = root?.querySelector<HTMLElement>(".panels");
const note = root?.querySelector<HTMLElement>(".note");
const twin = root?.querySelector<HTMLElement>(".twin");
if (!root || !form || !panels || !note || !twin) throw new Error("the trends markup changed");
const config: { metrics: Record<string, Metric>; adapters: { id: string; label: string }[] } = JSON.parse(
	root.querySelector("script")?.textContent ?? "",
);
const cache = new Map<string, Promise<History>>();
let turn = 0;

function node(parent: Element, name: string, attributes: Record<string, string | number>, text?: string) {
	const made = document.createElementNS(SVG, name);
	for (const [key, value] of Object.entries(attributes)) made.setAttribute(key, String(value));
	if (text !== undefined) made.textContent = text;
	parent.append(made);
	return made;
}

/** Say one value with its spread. */
function say(key: string, mark: Mark | undefined): string {
	const metric = config.metrics[key];
	if (mark === undefined) return "not measured";
	if (!mark) return absent(key);
	return `${format(mark[0], metric)} (${format(mark[1], metric, false)} to ${format(mark[2], metric)})`;
}

const date = (at: string) =>
	new Date(at).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

/** One scale per metric, shared by every transport. */
function domain(all: Point[][], key: string): [number, number] {
	const metric = config.metrics[key];
	const seen = all.flat().flatMap((point) => point.values[key]?.slice(1) ?? []) as number[];
	if (!seen.length) return [0, 1];
	if (metric.better === "zero") {
		const reach = Math.max(1, ...seen.map(Math.abs));
		return [-reach, reach];
	}
	const [low, high] = [Math.min(...seen), Math.max(...seen)];
	if (metric.better === "lower" || !metric.scale) {
		const power = 10 ** Math.floor(Math.log10(high || 1));
		return [0, power * ([1, 2, 5].find((step) => step * power >= high) ?? 10)];
	}
	// Start at a round tenth of the metric's own scale.
	const [bottom, top] = metric.scale;
	const step = (top - bottom) / 10;
	return [bottom + step * Math.min(9, Math.floor((low - bottom) / step)), top];
}

function draw(points: Point[], keys: string[], domains: [number, number][]): SVGSVGElement {
	const svg = document.createElementNS(SVG, "svg");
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
		node(svg, "rect", {
			class: "hit",
			x: left,
			y: 20,
			width: right - left,
			height: bottom - 20,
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
	svg.setAttribute("viewBox", `0 0 ${WIDTH} ${bottom + (split.length > 1 ? 36 : 20)}`);
	svg.setAttribute("aria-hidden", "true");
	return svg;
}

function table(rows: { label: string; points: Point[] }[], keys: string[]): HTMLTableElement {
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
	for (const { label, points } of rows) {
		const row = body.insertRow();
		cell(row, "th", [label], "row");
		for (const run of runs) {
			const point = points.find((found) => found.run_id === run.run_id);
			if (!point) cell(row, "td", [GAPS.missing]);
			else if (point.gap) cell(row, "td", [GAPS[point.gap]]);
			else
				cell(
					row,
					"td",
					keys.map((key, i) =>
						i ? `${config.metrics[key].label}: ${say(key, point.values[key])}` : say(key, point.values[key]),
					),
				);
		}
	}
	return made;
}

const pick = (name: string) => {
	const found = form.elements.namedItem(name);
	if (!(found instanceof HTMLSelectElement)) throw new Error(`no ${name} picker`);
	return found;
};

async function update() {
	if (!panels || !note || !twin) return;
	const mine = ++turn;
	const [metric, network, mode] = ["metric", "network", "mode"].map((name) => pick(name).value);
	note.textContent = config.metrics[metric].about;
	try {
		let found = cache.get(network);
		if (!found) {
			found = fetch(`/trends/${network}.json`).then((response) => {
				if (!response.ok) throw new Error(`HTTP ${response.status}`);
				return response.json();
			});
			cache.set(network, found);
		}
		const history = (await found)[mode as Mode];
		if (mine !== turn) return;
		const rows = config.adapters
			.filter(({ id }) => history[id])
			.map(({ id, label }) => ({ label, points: history[id] }));
		const keys = lanes(config.metrics, metric);
		const domains = keys.map((key) =>
			domain(
				rows.map(({ points }) => points),
				key,
			),
		);
		panels.replaceChildren(
			...rows.map(({ label, points }) => {
				const figure = document.createElement("figure");
				const caption = document.createElement("figcaption");
				caption.textContent = label;
				figure.append(caption, draw(points, keys, domains));
				return figure;
			}),
		);
		twin.replaceChildren(table(rows, keys));
		if (rows.length < config.adapters.length)
			note.textContent += rows.length ? " Stacks with no such row are left out." : " Nothing runs this way.";
	} catch (error) {
		cache.delete(network);
		if (mine === turn)
			note.textContent = `The history did not load (${error instanceof Error ? error.message : error}). Change a choice to retry.`;
	}
}

const asked = new URLSearchParams(location.search);
for (const name of ["metric", "network", "mode"]) {
	const value = asked.get(name);
	if (value && [...pick(name).options].some((option) => option.value === value)) pick(name).value = value;
}
form.addEventListener("submit", (event) => event.preventDefault());
form.addEventListener("change", () => {
	const chosen = new URLSearchParams(["metric", "network", "mode"].map((name) => [name, pick(name).value]));
	window.history.replaceState(null, "", `?${chosen}`);
	update();
});
update();
