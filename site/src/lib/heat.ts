// The heat scale: used strictly for objective delivery completeness (missing frames or sound).
// Subjective trade-offs (latency, freezes, VMAF, ViSQOL, lip sync, startup) render neutrally.

import type { Cell, Metric, Run, Spread } from "./data";

/** Heat shading is restricted to objective delivery completeness metrics only. */
export function heated(metric: Pick<Metric, "objective">): boolean {
	return metric.objective === true;
}

/** Background steps from perfect to worst. */
export const LIGHT = ["#f6f8f4", "#fbe9dc", "#f7d2b9", "#f0b48f", "#e49266", "#cf7244", "#a04a22", "#742f10"];
export const DARK = ["#1a231e", "#2b221a", "#43291a", "#61351d", "#864624", "#a9592a", "#e08d55", "#ffc49a"];
export const INK = ["#141d18", "#ffffff"];

/** WCAG relative luminance contrast between two hex colors. */
export function contrast(a: string, b: string): number {
	const [x, y] = [a, b].map((hex) => {
		const [r, g, blue] = [1, 3, 5]
			.map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
			.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
		return 0.2126 * r + 0.7152 * g + 0.0722 * blue;
	});
	return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** Pick the readable text color for a step. */
export function ink(background: string): string {
	return contrast(background, INK[0]) >= contrast(background, INK[1]) ? INK[0] : INK[1];
}

/** Distance from the best possible value. */
export function shortfall(metric: Metric, spread: Spread): number {
	return Math.abs(spread.median - (metric.better === "higher" ? (metric.scale?.[1] ?? 0) : 0));
}

export interface Scale {
	/** The value where each step begins, from perfect to worst. */
	edges: number[];
	step(spread: Spread | null): number;
}

/** Span perfect to the worst cell in the suite. The square root keeps one outage from hiding the rest. */
export function scale(run: Run, suite: string, key: string): Scale {
	const metric = run.metrics[key];
	const found = Object.entries(run.cells)
		.filter(([path, cell]) => path.split("/")[1] === suite && cell.status === "ok")
		.map(([, cell]) => (cell as Extract<Cell, { status: "ok" }>).summary[key])
		.filter((spread) => spread !== null)
		.map((spread) => shortfall(metric, spread));
	const worst = Math.max(0, ...found);
	const last = LIGHT.length - 1;
	const best = metric.better === "higher" ? (metric.scale?.[1] ?? 0) : 0;
	return {
		edges: LIGHT.map((_, step) => best + (metric.better === "higher" ? -1 : 1) * worst * (step / LIGHT.length) ** 2),
		// A seed that measured nothing is as bad as it gets.
		step: (spread) =>
			spread === null
				? last
				: worst === 0
					? 0
					: Math.min(last, Math.floor(Math.sqrt(shortfall(metric, spread) / worst) * LIGHT.length)),
	};
}

/** CSS variables for one theme. */
export function variables(steps: string[]): string {
	return steps.map((color, step) => `--heat-${step}:${color};--ink-${step}:${ink(color)}`).join(";");
}
