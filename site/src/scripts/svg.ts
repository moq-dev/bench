// Small helpers for charts drawn by script.

const SVG = "http://www.w3.org/2000/svg";

/** Make an empty drawing. The markup around it says the same in words. */
export function drawing(): SVGSVGElement {
	const svg = document.createElementNS(SVG, "svg");
	svg.setAttribute("class", "chart");
	svg.setAttribute("aria-hidden", "true");
	return svg;
}

/** Append one element. */
export function node(parent: Element, name: string, attributes: Record<string, string | number>, text?: string) {
	const made = document.createElementNS(SVG, name);
	for (const [key, value] of Object.entries(attributes)) made.setAttribute(key, String(value));
	if (text !== undefined) made.textContent = text;
	parent.append(made);
	return made;
}

/** Draw at this many pixels, without scaling. */
export function size(svg: SVGSVGElement, width: number, height: number) {
	for (const [key, value] of Object.entries({ viewBox: `0 0 ${width} ${height}`, width, height }))
		svg.setAttribute(key, String(value));
}

/** Round up to a tick step that gives about three gridlines. */
export function nice(top: number): number {
	const power = 10 ** Math.floor(Math.log10(top / 3));
	return power * ([1, 2, 5, 10].find((step) => step * power >= top / 3) ?? 10);
}

/** Say a time in ms or s, or that there is none. */
export const ms = (value: number | null) =>
	value === null ? "none" : Math.abs(value) >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`;

/** Fill a table row, with its first cell as the header. */
export function fill(section: HTMLTableSectionElement, cells: string[], tag: "th" | "td") {
	const row = section.insertRow();
	cells.forEach((text, i) => {
		const cell = document.createElement(i ? tag : "th");
		cell.setAttribute("scope", tag === "th" ? "col" : "row");
		cell.textContent = text;
		row.append(cell);
	});
}

/** Put lines of text in a tooltip, the first one strong. */
export function say(tip: HTMLElement, lines: string[]) {
	tip.replaceChildren(
		...lines.map((text, i) => {
			const line = document.createElement(i ? "span" : "strong");
			line.textContent = text;
			return line;
		}),
	);
}
