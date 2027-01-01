// Draws everything that is data as if with a marker. A line wobbles, but the same way in every build.

export type Point = [x: number, y: number];

/** Shorten a coordinate for a path. */
const at = (value: number) => Number(value.toFixed(1));

/** Random numbers from -1 to 1 that depend only on the seed. */
function random(seed: number): () => number {
	let state = (seed * 2654435761) >>> 0;
	return () => {
		state = (state + 0x6d2b79f5) >>> 0;
		let mixed = Math.imul(state ^ (state >>> 15), state | 1);
		mixed ^= mixed + Math.imul(mixed ^ (mixed >>> 7), mixed | 61);
		return ((mixed ^ (mixed >>> 14)) >>> 0) / 2 ** 31 - 1;
	};
}

/** `count` values that wander smoothly between -1 and 1, turning every `step`. */
export function noise(seed: number, count: number, step: number): number[] {
	const next = random(seed);
	const knots = Array.from({ length: Math.ceil(count / step) + 2 }, next);
	return Array.from({ length: count }, (_, i) => {
		const [from, to] = [knots[Math.floor(i / step)], knots[Math.floor(i / step) + 1]];
		return from + ((to - from) * (1 - Math.cos((Math.PI * (i % step)) / step))) / 2;
	});
}

/** Join points with a smooth curve. */
function curve(points: Point[], closed = false): string {
	const [[x, y], ...rest] = points;
	const ends = closed ? [...rest, points[0]] : rest;
	const turns = rest.map(([cx, cy], i) => {
		const [nx, ny] = ends[i + 1] ?? [cx, cy];
		return `Q${at(cx)} ${at(cy)} ${at((cx + nx) / 2)} ${at((cy + ny) / 2)}`;
	});
	return `M${at(x)} ${at(y)}${turns.join("")}${closed ? "Z" : ""}`;
}

/** Draw a line through points, straying up to `wobble` from it. */
export function line(points: Point[], seed: number, { wobble = 1.6, step = 9, closed = false } = {}): string {
	const fine = points.slice(1).flatMap(([x, y], i): Point[] => {
		const [px, py] = points[i];
		const count = Math.max(1, Math.floor(Math.hypot(x - px, y - py) / step));
		return Array.from({ length: count }, (_, j) => [px + ((x - px) * j) / count, py + ((y - py) * j) / count]);
	});
	const all = [...fine, points[points.length - 1]];
	const [dx, dy] = [noise(seed, all.length, 3), noise(seed + 99, all.length, 3)];
	return curve(
		all.map(([x, y], i) => [x + wobble * dx[i], y + wobble * dy[i]]),
		closed,
	);
}

/** A stretch of a line: as thick as `size`, from 0 to 1, or scribbled out without one. */
export interface Stretch {
	from: number;
	to: number;
	size: number | null;
}

/** How much a stroked outline adds on each side. */
const EDGE = 1.5;

/**
 * Draw stretches of a line as one marker stroke. `ink` needs a round outline of twice `EDGE`, `thin` must have none
 * because an outline would make the briefest pictures look longer than they were, and `scribble` is a thin line.
 */
export function ribbon(stretches: Stretch[], height: number, seed: number) {
	const end = Math.ceil(stretches.at(-1)?.to ?? 0);
	const [top, bottom, drift] = [noise(seed, end + 2, 13), noise(seed + 7, end + 2, 16), noise(seed + 13, end + 2, 62)];
	const middle = height / 2;
	const drawn = { ink: "", thin: "", scribble: "" };
	for (const { from, to, size } of stretches) {
		const width = to - from;
		if (size === null) {
			const turns = Math.max(1, Math.round(width / 5));
			const zigzag = Array.from({ length: turns }, (_, i): Point => {
				const x = from + (width * (i + 0.5)) / turns;
				return [x, middle + (i % 2 ? 1 : -1) * Math.min(5, height / 4) * (1 + 0.35 * top[Math.floor(x)])];
			});
			drawn.scribble += `M${[[from, middle + 2], ...zigzag, [to, middle - 2]].map(([x, y]) => `${at(x)} ${at(y)}`).join("L")}`;
			continue;
		}
		const half = (height * size) / 2;
		if (width < 3 * EDGE) {
			const [x, wide] = [at(from), at(Math.max(0.8, width))];
			drawn.thin += `M${x} ${at(middle - half)}h${wide}v${at(2 * half)}h${-wide}Z`;
			continue;
		}
		const [left, right] = [from + EDGE, to - EDGE];
		const count = Math.max(1, Math.round((right - left) / 10));
		const edge = (wander: number[], side: number) =>
			Array.from({ length: count + 1 }, (_, i): Point => {
				const x = left + ((right - left) * i) / count;
				// The tip of a marker is round.
				const round = (i === 0 || i === count) && count > 2 ? 0.72 : 1;
				const place = Math.floor(x);
				return [x, middle + 1.5 * drift[place] + side * ((half - EDGE) * round + wander[place])];
			});
		const outline = [...edge(top, -1), ...edge(bottom, 1).reverse()];
		drawn.ink += `M${outline.map(([x, y]) => `${at(x)} ${at(y)}`).join("L")}Z`;
	}
	return drawn;
}

/** Draw loudness, from 0 to 1, in one stroke that crosses the middle once per level. */
export function voice(levels: number[], width: number, height: number, seed: number): string {
	const wander = noise(seed, levels.length, 2);
	const points = levels.map((level, i): Point => {
		const swing = ((i % 2 ? -1 : 1) * level * height) / 2;
		return [
			(i * width) / (levels.length - 1),
			height / 2 + (Math.abs(swing) > 1 ? swing * (0.9 + 0.1 * wander[i]) : 0.9 * wander[i]),
		];
	});
	return `M${points.map(([x, y]) => `${at(x)} ${at(y)}`).join("L")}`;
}

/** Draw a face in a 40 by 40 box: happy, unsure, sad or gone. */
export function face(tone: number, seed: number): { strokes: string; eyes: Point[] } {
	const head = Array.from({ length: 18 }, (_, i): Point => {
		const turn = (i / 16) * 2 * Math.PI - 1.3;
		return [20 + 15 * Math.cos(turn), 20 + 15.4 * Math.sin(turn)];
	});
	const draw = (points: Point[], i: number) => line(points, seed + i, { wobble: 0.5, step: 4 });
	const mouth: Point[][] = [
		[
			[13, 24],
			[16, 27.5],
			[20, 28.6],
			[24, 27.5],
			[27.5, 23.5],
		],
		[
			[14, 26],
			[26.5, 25.5],
		],
		[
			[13.5, 28],
			[17, 25.2],
			[20, 24.6],
			[24, 25.4],
			[27, 28.4],
		],
		[
			[17, 27],
			[19, 23.4],
			[23, 23.6],
			[24, 27.4],
			[21, 30.8],
			[17.4, 29],
			[17, 26.6],
		],
	];
	const crosses: Point[][] = [
		[
			[12, 13],
			[17, 19],
		],
		[
			[17, 13],
			[12, 19],
		],
		[
			[23, 13],
			[28, 19],
		],
		[
			[28, 13],
			[23, 19],
		],
	];
	return {
		strokes: [
			line(head, seed, { wobble: 1.3, step: 99 }),
			draw(mouth[tone], 1),
			...(tone === 3 ? crosses.map((cross, i) => draw(cross, i + 2)) : []),
		].join(""),
		eyes:
			tone === 3
				? []
				: [
						[14.5, 16.5],
						[25, 16],
					],
	};
}
