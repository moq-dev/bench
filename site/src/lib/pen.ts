// Draws everything that is data as if with a marker. A line wobbles, but the same way in every build.

import type { Tone } from "./severity";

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
	const end = Math.max(0, ...stretches.map(({ to }) => Math.ceil(to)));
	const [top, bottom, drift] = [noise(seed, end + 2, 13), noise(seed + 7, end + 2, 16), noise(seed + 13, end + 2, 62)];
	const atIndex = (x: number) => Math.max(0, Math.min(end, Math.floor(x)));
	const middle = height / 2;
	const drawn = { ink: "", thin: "", scribble: "" };
	for (const { from, to, size } of stretches) {
		const width = to - from;
		if (size === null) {
			const turns = Math.max(1, Math.round(width / 5));
			const zigzag = Array.from({ length: turns }, (_, i): Point => {
				const x = from + (width * (i + 0.5)) / turns;
				return [x, middle + (i % 2 ? 1 : -1) * Math.min(5, height / 4) * (1 + 0.35 * top[atIndex(x)])];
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
		// Keep top strictly above bottom even at tiny shares (low VMAF) so the polygon never twists inside-out.
		const span = Math.max(0.1, half - EDGE);
		const jitter = Math.min(1, span * 0.4);
		const edge = (wander: number[], side: number) =>
			Array.from({ length: count + 1 }, (_, i): Point => {
				const x = left + ((right - left) * i) / count;
				// The tip of a marker is round.
				const round = (i === 0 || i === count) && count > 2 ? 0.72 : 1;
				const place = atIndex(x);
				return [x, middle + 1.5 * drift[place] + side * (span * round + jitter * wander[place])];
			});
		const outline = [...edge(top, -1), ...edge(bottom, 1).reverse()];
		drawn.ink += `M${outline.map(([x, y]) => `${at(x)} ${at(y)}`).join("L")}Z`;
	}
	return drawn;
}

/** Draw loudness, from 0 to 1, in one stroke that crosses the middle once per level. */
export function voice(levels: number[], width: number, height: number, seed: number): string {
	if (!levels.length) return "";
	const wander = noise(seed, levels.length, 2);
	const span = Math.max(1, levels.length - 1);
	const points = levels.map((level, i): Point => {
		const swing = ((i % 2 ? -1 : 1) * level * height) / 2;
		return [(i * width) / span, height / 2 + (Math.abs(swing) > 1 ? swing * (0.9 + 0.1 * wander[i]) : 0.9 * wander[i])];
	});
	return `M${points.map(([x, y]) => `${at(x)} ${at(y)}`).join("L")}`;
}

/** How wide and high a mark is, like a wider face. */
export const MARK = [60, 40] as const;

/** A number that is drawn as big as it is, without saying if that is good. */
export interface Mark {
	/** Strokes, or their outline where `solid`. */
	ink: string;
	solid?: boolean;
	/** What it is measured against. */
	faint?: string;
}

/** Draw seconds as lines across, one for each, which end in an arrow where there is no room for more. */
export function laps(value: number, seed: number): Mark {
	const [width, height] = MARK;
	const [most, gap, full] = [3, 9, width - 6];
	const count = Math.min(most, Math.max(1, Math.ceil(value)));
	const top = (height - gap * (count - 1)) / 2;
	const draw = (points: Point[], i: number) => line(points, seed + i, { wobble: 0.7, step: 7 });
	const across = (share: number, i: number) =>
		draw(
			[
				[3, top + gap * i],
				[3 + Math.max(0.1, full * share), top + gap * i],
			],
			i,
		);
	const lines = Array.from({ length: count }, (_, i) => across(Math.min(1, value - i), i));
	const [tip, y] = [3 + full, top + gap * (count - 1)];
	const arrow: Point[] = [
		[tip - 6, y - 5],
		[tip, y],
		[tip - 6, y + 5],
	];
	return { ink: [...lines, value > most ? draw(arrow, most) : ""].join(""), faint: across(1, count - 1) };
}

/** Draw a share of the whole as a stroke that is as thick. */
export function thickness(share: number, seed: number): Mark {
	const [width, height] = MARK;
	const tall = 22;
	const { ink } = ribbon([{ from: 2, to: width - 2, size: share }], tall, seed);
	// The stroke is drawn from the top of its own box, which belongs in the middle.
	return { ink: ink.replace(/ ([\d.-]+)(?=[LZ])/g, (_, y) => ` ${at(Number(y) + (height - tall) / 2)}`), solid: true };
}

/** Keep a tally in fives, which fills up at twenty. */
export function tally(count: number, seed: number): Mark {
	const [width, height] = MARK;
	const shown = Math.min(20, count);
	const rows = Math.ceil(shown / 10);
	const [step, apart, tall] = [5, 27, rows > 1 ? 14 : 20];
	const marks = Array.from({ length: shown }, (_, i) => {
		const [row, place] = [Math.floor(i / 10), i % 10];
		const [group, mark] = [Math.floor(place / 5), place % 5];
		const here = Math.min(10, shown - 10 * row);
		// As wide as what is in this row, so that it sits in the middle.
		const wide = here > 5 ? apart + step * Math.min(3, here - 6) : step * Math.min(3, here - 1);
		const x = (width - wide) / 2 + apart * group + step * mark;
		const y = (height - rows * tall - (rows - 1) * 4) / 2 + row * (tall + 4);
		const ends: Point[] =
			mark < 4
				? [
						[x + 0.6, y],
						[x - 0.6, y + tall],
					]
				: [
						[x - step * 4 - 3, y + tall - 4],
						[x - step + 3, y + 4],
					];
		return line(ends, seed + i, { wobble: 0.8, step: 7 });
	});
	return { ink: marks.join("") };
}

/** Draw a face in a 40 by 40 box: happy, unsure, sad or gone. */
export function face(tone: Tone, seed: number): { strokes: string; eyes: Point[] } {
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
