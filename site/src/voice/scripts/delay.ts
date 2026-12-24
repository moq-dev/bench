// Draws how late each moment of a turn reached the other end, or that it never did.

import { drawing, fill, ms, nice, node, say } from "@/scripts/svg";
import { type Band, made, parse, parts, spans, type Tick } from "@/voice/lib/delay";

interface Config {
	/** How long the turn lasts, if anything measured it. */
	seconds: number | null;
	/** What the test does to the line that carries the turn, and when. */
	bands: Band[];
	/** Whether the turn is the agent's reply, which most agents send faster than it plays. */
	reply: boolean;
}

const [LEFT, RIGHT, TOP, PLOT, LANE] = [52, 10, 22, 190, 14];

function draw(chart: HTMLElement, ticks: Tick[], bands: Band[]) {
	const width = Math.max(300, chart.clientWidth);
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
	const height = foot + 24;
	for (const [key, value] of Object.entries({ viewBox: `0 0 ${width} ${height}`, width, height }))
		svg.setAttribute(key, String(value));
	return { svg, x, cross, end };
}

function table(ticks: Tick[]): HTMLTableElement {
	const made = document.createElement("table");
	made.className = "numbers";
	fill(made.createTHead(), ["Moment said", "Arrived", "Least delay", "Most delay"], "th");
	const body = made.createTBody();
	for (const { at, arrived, low, high } of parts(ticks))
		fill(body, [`${at.toFixed(1)} s`, `${Math.round(100 * arrived)}%`, ms(low), ms(high)], "td");
	return made;
}

async function get(url: string | URL): Promise<Response> {
	const response = await fetch(url);
	if (!response.ok) throw new Error(`HTTP ${response.status}`);
	return response;
}

/** Read one seed's timeline, and which part of the turn each band hit. */
async function read(href: string, { seconds, bands, reply }: Config) {
	const [log, adapter] = await Promise.all([
		get(href).then((response) => response.text()),
		reply ? get(new URL("adapter.json", href)).then((response) => response.json()) : null,
	]);
	const ticks = parse(log, seconds);
	return { ticks, bands: adapter ? made(bands, adapter.agent.tts_handoff_ms, ticks) : bands };
}

/** Keep one chart and the visible seed's player in step. */
export function delay(root: HTMLElement) {
	const config: Config = JSON.parse(root.querySelector("script")?.textContent ?? "");
	const [chart, tip, status, twin] = ["[role=slider]", ".tip", ".status", ".twin"].map((name) =>
		root.querySelector<HTMLElement>(name),
	);
	if (!chart || !tip || !status || !twin) throw new Error("the delay markup changed");
	const cache = new Map<string, ReturnType<typeof read>>();
	let ticks: Tick[] = [];
	let bands: Band[] = [];
	let view: ReturnType<typeof draw> | undefined;
	let index = 0;
	let wanted = "";
	const player = () =>
		[...document.querySelectorAll<HTMLAudioElement>("audio[data-chart]")].find((audio) => audio.offsetParent !== null);

	function point(to: number, tipped: boolean) {
		if (!view || !ticks.length || !chart || !tip) return;
		index = Math.max(0, Math.min(ticks.length - 1, to));
		const { at, delay } = ticks[index];
		view.cross.setAttribute("transform", `translate(${view.x(at)} 0)`);
		view.cross.setAttribute("visibility", "visible");
		const band = bands.find(({ from, to: until }) => at >= from && at < (until ?? view?.end ?? 0));
		const said = [
			delay === null ? "Never arrived" : `${ms(delay)} late`,
			`Said at ${at.toFixed(2)} s`,
			...(band ? [band.label] : []),
		];
		chart.setAttribute("aria-valuenow", at.toFixed(2));
		chart.setAttribute("aria-valuetext", said.join(", "));
		tip.hidden = !tipped;
		if (!tipped) return;
		say(tip, said);
		const from = view.x(at);
		tip.style.left = `${Math.max(0, from + 14 + tip.offsetWidth < chart.clientWidth ? from + 14 : from - 14 - tip.offsetWidth)}px`;
	}

	function render() {
		if (!chart || !ticks.length) return;
		view = draw(chart, ticks, bands);
		chart.replaceChildren(view.svg);
		chart.setAttribute("aria-valuemax", view.end.toFixed(2));
	}

	async function load(seed: string) {
		if (!chart || !status || !twin) return;
		wanted = seed;
		status.hidden = false;
		status.textContent = "Loading the timeline";
		const link = document.querySelector<HTMLAnchorElement>(`a[data-timeline="${seed}"]`);
		try {
			if (!link) throw new Error(`no timeline for seed ${seed}`);
			const found = cache.get(seed) ?? read(link.href, config);
			cache.set(seed, found);
			const loaded = await found;
			if (wanted !== seed) return;
			({ ticks, bands } = loaded);
			index = 0;
			status.hidden = true;
			chart.hidden = false;
			render();
			twin.replaceChildren(table(ticks));
		} catch (error) {
			cache.delete(seed);
			if (wanted !== seed) return;
			chart.hidden = true;
			status.textContent = `The timeline did not load (${error instanceof Error ? error.message : error}). Pick the seed again to retry.`;
		}
	}

	const locate = (event: PointerEvent) => {
		if (!view || !chart) return 0;
		const { x, end } = view;
		return Math.round((100 * (event.clientX - chart.getBoundingClientRect().left - x(0)) * end) / (x(end) - x(0)));
	};
	const seek = () => {
		const audio = player();
		if (audio) audio.currentTime = ticks[index].at;
	};
	chart.addEventListener("pointermove", (event) => point(locate(event), true));
	chart.addEventListener("click", (event) => {
		point(locate(event as PointerEvent), true);
		seek();
	});
	for (const name of ["pointerleave", "blur"])
		chart.addEventListener(name, () => {
			tip.hidden = true;
		});
	chart.addEventListener("keydown", (event) => {
		const moves: Record<string, number> = {
			ArrowRight: index + 1,
			ArrowUp: index + 1,
			ArrowLeft: index - 1,
			ArrowDown: index - 1,
			PageUp: index + 50,
			PageDown: index - 50,
			Home: 0,
			End: ticks.length - 1,
		};
		if (event.key === "Enter") seek();
		else if (event.key === "Escape") tip.hidden = true;
		else if (event.key in moves) {
			event.preventDefault();
			point(moves[event.key], true);
		}
	});
	document.addEventListener(
		"timeupdate",
		(event) => {
			const audio = event.target as HTMLAudioElement;
			if (audio !== player() || audio.paused) return;
			const now = Math.round(100 * audio.currentTime);
			point(now, false);
			// Late speech plays on after the last moment was said.
			if (now >= ticks.length) view?.cross.setAttribute("visibility", "hidden");
		},
		{ capture: true },
	);
	for (const input of document.querySelectorAll<HTMLInputElement>("input[name=seed]")) {
		input.addEventListener("change", () => {
			for (const audio of document.querySelectorAll("audio")) audio.pause();
			load(input.value);
		});
		if (input.checked) load(input.value);
	}
	let last = chart.clientWidth;
	new ResizeObserver(() => {
		if (chart.clientWidth === last || chart.hidden) return;
		last = chart.clientWidth;
		render();
	}).observe(chart);
}
