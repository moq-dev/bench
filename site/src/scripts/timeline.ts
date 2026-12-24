// Draws a seed's timeline: what the link could carry, and what reached the viewer.

import { finish, holds, parse, type Row, seconds, sizes } from "@/lib/timeline";

interface Config {
	warmup: number;
	duration: number;
	/** Capacity from each moment, empty when the link has no limit. */
	steps: { at: number; bits: number; label: string }[];
}

const SVG = "http://www.w3.org/2000/svg";
const LEFT = 52;
const RIGHT = 16;

function node(parent: Element, name: string, attributes: Record<string, string | number>, text?: string) {
	const made = document.createElementNS(SVG, name);
	for (const [key, value] of Object.entries(attributes)) made.setAttribute(key, String(value));
	if (text !== undefined) made.textContent = text;
	parent.append(made);
	return made;
}

/** Round up to a tick step that gives about three gridlines. */
function nice(top: number): number {
	const power = 10 ** Math.floor(Math.log10(top / 3));
	return power * ([1, 2, 5, 10].find((step) => step * power >= top / 3) ?? 10);
}

const ms = (value: number | null) =>
	value === null ? "none" : Math.abs(value) >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`;
const signed = (value: number | null) =>
	value === null ? "none" : `${Math.round(value) > 0 ? "+" : ""}${ms(value)}`.replace("-", "\u2212");
const clock = (at: number) => `${at < 0 ? "\u2212" : ""}${Math.abs(at).toFixed(2)} s`;

function draw(chart: HTMLElement, rows: Row[], config: Config) {
	const { warmup, duration, steps } = config;
	const width = Math.max(300, chart.clientWidth);
	const [start, end] = [-warmup, finish(rows, duration)];
	const x = (at: number) => LEFT + ((at - start) / (end - start)) * (width - LEFT - RIGHT);
	const fresh = rows.filter((row) => row.fresh);
	const still = holds(rows, start, end);

	const svg = document.createElementNS(SVG, "svg");
	svg.setAttribute("aria-hidden", "true");
	let y = 22;
	node(svg, "text", { x: x(0) + 6, y: 13, class: "strong" }, "Scored");
	node(svg, "text", { x: LEFT, y: 13 }, width < 520 ? "Warmup" : "Warmup, not scored");

	const title = (text: string) => {
		node(svg, "text", { x: LEFT, y: y + 12, class: "strong" }, text);
		y += 20;
	};
	const label = (text: string, at: number) => node(svg, "text", { x: LEFT - 8, y: at + 4, "text-anchor": "end" }, text);

	if (steps.length) {
		title("Link capacity");
		const height = 46;
		const top = Math.max(...steps.map((step) => step.bits));
		const level = (bits: number) => y + height - (bits / top) * (height - 14);
		const line = steps.map((step, i) => `${i ? `H${x(step.at)}V` : `M${x(start)} `}${level(step.bits)}`).join("");
		node(svg, "path", { class: "capacity-fill", d: `${line}H${x(end)}V${y + height}H${x(start)}Z` });
		node(svg, "path", { class: "capacity-line", d: `${line}H${x(end)}` });
		steps.forEach((step, i) => {
			const from = x(step.at);
			const room = (steps[i + 1] ? x(steps[i + 1].at) : x(end)) - from;
			if (room > 7 * step.label.length + 8) node(svg, "text", { x: from + 5, y: level(step.bits) - 4 }, step.label);
		});
		y += height + 16;
	}

	/** Draw lines that break wherever the picture stood still for long or nothing matched. */
	const plot = (key: "video" | "audio" | "sync", at: (value: number) => number, name: string) => {
		let path = "";
		let pen: number | undefined;
		for (const row of fresh) {
			const value = row[key];
			if (value === null) {
				pen = undefined;
				continue;
			}
			path += `${pen !== undefined && row.at - pen < 0.25 ? "L" : "M"}${x(row.at).toFixed(1)} ${at(value).toFixed(1)}`;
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
	for (const { from, to, size, height } of sizes(rows, end)) {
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
				size,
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

	const height = y + 24;
	svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
	svg.setAttribute("width", String(width));
	svg.setAttribute("height", String(height));
	return { svg, x, cross, start, end, still };
}

function table(rows: Row[], config: Config): HTMLTableElement {
	const made = document.createElement("table");
	made.className = "numbers";
	const add = (cells: string[], tag: "th" | "td", section: HTMLTableSectionElement) => {
		const row = section.insertRow();
		cells.forEach((text, i) => {
			const cell = document.createElement(i ? tag : "th");
			cell.scope = tag === "th" ? "col" : "row";
			cell.textContent = text;
			row.append(cell);
		});
	};
	add(["Second", "New frames", "Video delay", "Audio delay", "Lip sync", "Frozen", "Size"], "th", made.createTHead());
	const body = made.createTBody();
	for (const found of seconds(rows, -config.warmup, finish(rows, config.duration))) {
		add(
			[
				`${`${found.at}`.replace("-", "\u2212")}${found.at < 0 ? " (warmup)" : ""}`,
				`${found.frames}`,
				ms(found.video),
				ms(found.audio),
				signed(found.sync),
				`${Math.round(1000 * found.frozen)} ms`,
				found.size || "none",
			],
			"td",
			body,
		);
	}
	return made;
}

/** Keep one chart and the visible seed's player in step. */
export function timeline(root: HTMLElement) {
	const config: Config = JSON.parse(root.querySelector("script")?.textContent ?? "");
	const chart = root.querySelector<HTMLElement>("[role=slider]");
	const tip = root.querySelector<HTMLElement>(".tip");
	const status = root.querySelector<HTMLElement>(".status");
	const twin = root.querySelector<HTMLElement>(".twin");
	if (!chart || !tip || !status || !twin) throw new Error("the timeline markup changed");
	const cache = new Map<string, Promise<Row[]>>();
	let rows: Row[] = [];
	let view: ReturnType<typeof draw> | undefined;
	let index = 0;
	let wanted = "";

	const player = () =>
		[...document.querySelectorAll<HTMLVideoElement>("video")].find((video) => video.offsetParent !== null);

	function point(to: number, tipped: boolean) {
		if (!view || !rows.length || !chart || !tip) return;
		index = Math.max(0, Math.min(rows.length - 1, to));
		const row = rows[index];
		const at = view.x(row.at);
		view.cross.setAttribute("transform", `translate(${at} 0)`);
		view.cross.setAttribute("visibility", "visible");
		const rate = config.steps.findLast((step) => step.at <= Math.max(0, row.at))?.label;
		const hold = view.still.find(({ from, to: until }) => row.at > from && row.at < until);
		const said = [
			`${clock(row.at)}${row.at < 0 ? ", warmup" : ""}`,
			`Video ${ms(row.video)}`,
			`Audio ${ms(row.audio)}`,
			`Lip sync ${signed(row.sync)}`,
			hold ? `Frozen for ${ms(1000 * (row.at - hold.from))}` : `Picture ${row.size}`,
			...(rate ? [`Link ${rate}`] : []),
		];
		chart.setAttribute("aria-valuenow", row.at.toFixed(2));
		chart.setAttribute("aria-valuetext", said.join(", "));
		tip.hidden = !tipped;
		if (!tipped) return;
		tip.replaceChildren(
			...said.map((text, i) => {
				const line = document.createElement(i ? "span" : "strong");
				line.textContent = text;
				return line;
			}),
		);
		const side = at + 14 + tip.offsetWidth < chart.clientWidth ? at + 14 : at - 14 - tip.offsetWidth;
		tip.style.left = `${Math.max(0, side)}px`;
	}

	/** Find the last frame shown by a moment. */
	function nearest(at: number) {
		const after = rows.findIndex((row) => row.at > at);
		return after === -1 ? rows.length - 1 : Math.max(0, after - 1);
	}

	function render() {
		if (!chart || !rows.length) return;
		view = draw(chart, rows, config);
		chart.replaceChildren(view.svg);
		chart.setAttribute("aria-valuemin", view.start.toFixed(2));
		chart.setAttribute("aria-valuemax", view.end.toFixed(2));
	}

	async function load(seed: string) {
		if (!chart || !status || !twin) return;
		wanted = seed;
		// Fetch just enough of the shown seed's clip for its first picture.
		const video = player();
		if (video?.preload === "none") video.preload = "metadata";
		const link = document.querySelector<HTMLAnchorElement>(`a[data-timeline="${seed}"]`);
		if (!link) throw new Error(`no timeline for seed ${seed}`);
		status.textContent = "Loading the timeline";
		status.hidden = false;
		try {
			let found = cache.get(seed);
			if (!found) {
				found = fetch(link.href).then(async (response) => {
					if (!response.ok) throw new Error(`HTTP ${response.status}`);
					return parse(await response.text(), config.warmup);
				});
				cache.set(seed, found);
			}
			const loaded = await found;
			if (wanted !== seed) return;
			// The player keeps repeating the last picture after scoring ends.
			const end = finish(loaded, config.duration);
			rows = loaded.filter((row) => row.at <= end);
			index = nearest(0);
			status.hidden = rows.length > 0;
			status.textContent = rows.length ? "" : "No frame reached the viewer.";
			chart.hidden = !rows.length;
			render();
			twin.replaceChildren(table(rows, config));
		} catch (error) {
			cache.delete(seed);
			if (wanted !== seed) return;
			chart.hidden = true;
			status.textContent = `The timeline did not load (${error instanceof Error ? error.message : error}). Pick the seed again to retry.`;
		}
	}

	const locate = (event: PointerEvent) => {
		if (!view || !chart) return 0;
		const { start, end, x } = view;
		const inside = event.clientX - chart.getBoundingClientRect().left;
		return start + ((inside - x(start)) / (x(end) - x(start))) * (end - start);
	};
	const seek = () => {
		const video = player();
		if (!video) return;
		video.preload = "auto";
		video.currentTime = Math.max(0, rows[index].at + config.warmup);
	};
	chart.addEventListener("pointermove", (event) => point(nearest(locate(event)), true));
	chart.addEventListener("pointerleave", () => {
		tip.hidden = true;
	});
	chart.addEventListener("click", (event) => {
		point(nearest(locate(event as PointerEvent)), true);
		seek();
	});
	chart.addEventListener("blur", () => {
		tip.hidden = true;
	});
	chart.addEventListener("keydown", (event) => {
		const by = (at: number) => nearest((rows[index]?.at ?? 0) + at);
		const moves: Record<string, () => number> = {
			ArrowRight: () => index + 1,
			ArrowUp: () => index + 1,
			ArrowLeft: () => index - 1,
			ArrowDown: () => index - 1,
			PageUp: () => by(1),
			PageDown: () => by(-1),
			Home: () => 0,
			End: () => rows.length - 1,
		};
		if (event.key === "Enter") seek();
		else if (event.key === "Escape") tip.hidden = true;
		else if (moves[event.key]) {
			event.preventDefault();
			point(moves[event.key](), true);
		}
	});
	document.addEventListener(
		"timeupdate",
		(event) => {
			const video = event.target as HTMLVideoElement;
			if (video === player() && !video.paused) point(nearest(video.currentTime - config.warmup), false);
		},
		{ capture: true },
	);

	document.querySelectorAll<HTMLInputElement>("input[name=seed]").forEach((input) => {
		input.addEventListener("change", () => {
			for (const video of document.querySelectorAll("video")) video.pause();
			load(input.value);
		});
		if (input.checked) load(input.value);
	});
	let last = chart.clientWidth;
	new ResizeObserver(() => {
		if (chart.clientWidth === last || chart.hidden) return;
		last = chart.clientWidth;
		render();
	}).observe(chart);
}
