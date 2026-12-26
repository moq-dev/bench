import type { Measured, Seed } from "./data";
import type { Value } from "./readout";

interface Dot {
	x: number;
	y: number;
}

/** Distance from the median in units of this axis's observed range.
 * For even samples, distance to the middle interval differs from distance
 * to its midpoint by the same constant for every observation. */
function distance(values: number[]) {
	values.sort((a, b) => a - b);
	const low = values[Math.floor((values.length - 1) / 2)];
	const high = values[Math.floor(values.length / 2)];
	const range = values[values.length - 1] - values[0];
	return (value: number) => (range ? Math.max(low - value, value - high, 0) / range : 0);
}

/** Only complete pairs enter the medoid calculation. Keep their original
 * indices into readout().seeds, including when one axis has no summary. */
export function observations(cell: Pick<Measured<Pick<Seed, "metrics">>, "seeds">, xKey: string, yKey: string) {
	const seeds = Object.entries(cell.seeds).map(([id, { metrics }], index) => ({
		seed: Number(id),
		index,
		x: metrics[xKey],
		y: metrics[yKey],
		metrics,
	}));
	const missing = seeds.filter(({ x, y }) => x == null || y == null);
	const points = seeds.flatMap(({ x, y, ...rest }) => (x == null || y == null ? [] : [{ ...rest, x, y }]));
	const dx = distance(points.map(({ x }) => x));
	const dy = distance(points.map(({ y }) => y));
	const cost = ({ x, y }: Dot) => dx(x) + dy(y);
	points.sort((a, b) => cost(a) - cost(b) || a.seed - b.seed);
	return { points, missing };
}

/** A partial result has no aggregate range. List every seed in that case. */
export const span = (value: Value) => value.range || value.seeds.join(", ");

/** Place labels around their anchors, keeping every seed and prior label clear. */
export function place(dots: Dot[], left: number, right: number, bottom: number) {
	const taken = dots.map(({ x, y }) => ({ left: x - 6, right: x + 6, top: y - 6, bottom: y + 6 }));
	return (dot: Dot, text: string) => {
		const width = 6.6 * text.length;
		const clamp = (x: number) => Math.max(left, Math.min(x, right - width));
		const sides = [clamp(dot.x + 8), clamp(dot.x - 8 - width), clamp(dot.x - width / 2)];
		for (let offset = 9; offset < bottom; offset += 15) {
			for (const y of [dot.y - offset, dot.y + offset + 8]) {
				if (y < 11 || y + 3 > bottom) continue;
				for (const x of sides) {
					if (taken.some((box) => x + width >= box.left && x <= box.right && y + 3 >= box.top && y - 11 <= box.bottom))
						continue;
					taken.push({ left: x, right: x + width, top: y - 11, bottom: y + 3 });
					return { x, y };
				}
			}
		}
		return { x: sides[0], y: Math.max(11, dot.y - 9) };
	};
}
