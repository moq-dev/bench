// Keeps a chart of one seed's timeline and that seed's player in step. Each kind of chart says what to load and draw.

import { get, keep, why } from "./load";
import { fill, say } from "./svg";

/** A drawing of a timeline, and where its moments are. */
export interface Drawing {
	svg: SVGSVGElement;
	/** The line that marks the chosen moment, drawn at zero. */
	cross: Element;
	x: (at: number) => number;
	start: number;
	end: number;
}

/** One seed's timeline. */
export interface Timeline {
	/** When each row was, in seconds. */
	at: number[];
	draw: (width: number) => Drawing;
	/** Say what happened at a row, the most important first. */
	describe: (row: number) => string[];
	/** The same data in words, under its headings. */
	table: { head: string[]; rows: string[][] };
}

export interface Chart<Config> {
	/** Read a seed's timeline file. Another seed may be checked by the time it loads, so never ask the page which one. */
	read: (file: Response, config: Config, seed: string) => Promise<Timeline>;
	/** Find the row that a moment belongs to. It may lie outside the timeline. */
	nearest: (at: number[], moment: number) => number;
	/** How far the page keys move, in seconds. */
	page: number;
	/** How long the clip plays before the timeline's zero, in seconds. */
	lead: (config: Config) => number;
}

export function clearFailedLoad(
	chart: Pick<HTMLElement, "replaceChildren"> & { hidden: boolean | string },
	twin: Pick<HTMLElement, "replaceChildren">,
	tip?: Pick<HTMLElement, "hidden">,
) {
	chart.replaceChildren();
	twin.replaceChildren();
	chart.hidden = true;
	if (tip) tip.hidden = true;
}

/** Bring one chart to life. Its markup is in Scrubber.astro. */
export function scrubber<Config>(root: HTMLElement, { read, nearest, page, lead }: Chart<Config>) {
	const find = (selector: string) => {
		const found = root.querySelector<HTMLElement>(selector);
		if (!found) throw new Error(`the chart's markup has no ${selector}`);
		return found;
	};
	const [chart, tip, status, twin] = ["[role=slider]", ".tip", ".status", ".twin"].map(find);
	const config: Config = JSON.parse(find("script").textContent ?? "");
	const offset = lead(config);
	const timeline = keep(async (seed) => {
		const link = document.querySelector<HTMLAnchorElement>(`a[data-timeline="${seed}"]`);
		if (!link) throw new Error(`no timeline for seed ${seed}`);
		return read(await get(link.href), config, seed);
	});
	let shown: Timeline | undefined;
	let view: Drawing | undefined;
	let index = 0;
	let wanted = "";
	/** The chart's width when last drawn. */
	let drawn = 0;

	const player = () =>
		[...document.querySelectorAll<HTMLMediaElement>("[data-chart]")].find((media) => media.offsetParent !== null);
	const hide = () => {
		tip.hidden = true;
	};

	function point(to: number, tipped: boolean) {
		if (!view || !shown) return;
		index = Math.max(0, Math.min(shown.at.length - 1, to));
		const at = shown.at[index];
		const x = view.x(at);
		view.cross.setAttribute("transform", `translate(${x} 0)`);
		view.cross.setAttribute("visibility", "visible");
		const said = shown.describe(index);
		chart.setAttribute("aria-valuenow", at.toFixed(2));
		chart.setAttribute("aria-valuetext", said.join(", "));
		tip.hidden = !tipped;
		if (!tipped) return;
		say(tip, said);
		const side = x + 14 + tip.offsetWidth < chart.clientWidth ? x + 14 : x - 14 - tip.offsetWidth;
		tip.style.left = `${Math.max(0, side)}px`;
	}

	function render() {
		if (!shown) return;
		drawn = chart.clientWidth;
		view = shown.draw(Math.max(300, drawn));
		chart.replaceChildren(view.svg);
		chart.setAttribute("aria-valuemin", view.start.toFixed(2));
		chart.setAttribute("aria-valuemax", view.end.toFixed(2));
	}

	async function load(seed: string) {
		wanted = seed;
		// Fetch just enough of the shown seed's clip for its first picture.
		const media = player();
		if (media instanceof HTMLVideoElement && media.preload === "none") media.preload = "metadata";
		status.textContent = "Loading the timeline";
		status.hidden = false;
		try {
			const found = await timeline(seed);
			if (wanted !== seed) return;
			const empty = !found.at.length;
			[shown, view] = [empty ? undefined : found, undefined];
			index = Math.max(0, nearest(found.at, 0));
			status.textContent = empty ? "Nothing was received." : "";
			status.hidden = !empty;
			if (empty) {
				chart.replaceChildren();
				chart.hidden = true;
				tip.hidden = true;
			} else {
				chart.hidden = false;
				render();
			}
			const table = document.createElement("table");
			table.className = "numbers";
			fill(table.createTHead(), found.table.head, "th");
			const body = table.createTBody();
			for (const row of found.table.rows) fill(body, row, "td");
			twin.replaceChildren(table);
		} catch (error) {
			if (wanted !== seed) return;
			shown = view = undefined;
			index = 0;
			clearFailedLoad(chart, twin, tip);
			status.textContent = `The timeline did not load (${why(error)}). Pick the seed again to retry.`;
		}
	}

	/** Find the row under the pointer. */
	const under = (event: MouseEvent) => {
		if (!view || !shown) return 0;
		const { start, end, x } = view;
		const inside = event.clientX - chart.getBoundingClientRect().left;
		return nearest(shown.at, start + ((inside - x(start)) / (x(end) - x(start))) * (end - start));
	};
	const seek = () => {
		const media = player();
		if (!media || !shown) return;
		media.preload = "auto";
		media.currentTime = Math.max(0, shown.at[index] + offset);
	};
	chart.addEventListener("pointermove", (event) => point(under(event), true));
	chart.addEventListener("pointerleave", hide);
	chart.addEventListener("blur", hide);
	chart.addEventListener("click", (event) => {
		point(under(event), true);
		seek();
	});
	chart.addEventListener("keydown", (event) => {
		if (!shown) return;
		const { at } = shown;
		const moves: Record<string, () => number> = {
			ArrowRight: () => index + 1,
			ArrowUp: () => index + 1,
			ArrowLeft: () => index - 1,
			ArrowDown: () => index - 1,
			PageUp: () => nearest(at, at[index] + page),
			PageDown: () => nearest(at, at[index] - page),
			Home: () => 0,
			End: () => at.length - 1,
		};
		if (event.key === "Enter") seek();
		else if (event.key === "Escape") hide();
		else if (moves[event.key]) {
			event.preventDefault();
			point(moves[event.key](), true);
		}
	});
	document.addEventListener(
		"timeupdate",
		(event) => {
			const media = event.target as HTMLMediaElement;
			if (!shown || !view || media !== player() || media.paused) return;
			const now = media.currentTime - offset;
			point(nearest(shown.at, now), false);
			// The clip may play on after the timeline ends.
			if (now > view.end) view.cross.setAttribute("visibility", "hidden");
		},
		{ capture: true },
	);
	for (const input of document.querySelectorAll<HTMLInputElement>("input[name=seed]")) {
		input.addEventListener("change", () => {
			for (const media of document.querySelectorAll<HTMLMediaElement>("audio, video")) media.pause();
			load(input.value);
		});
		if (input.checked) load(input.value);
	}
	new ResizeObserver(() => {
		if (chart.clientWidth !== drawn && !chart.hidden) render();
	}).observe(chart);
}
