import { expect, test } from "bun:test";
import { isolated } from "@/lib/timeline";
import { draw as drawComparator } from "@/scripts/comparator";
import { clearFailedLoad } from "@/scripts/scrubber";
import { draw as drawTimeline } from "@/scripts/timeline";

class ElementStub {
	readonly children: ElementStub[] = [];
	readonly attributes = new Map<string, string>();
	readonly name: string;
	constructor(name = "element") {
		this.name = name;
	}
	textContent = "";
	setAttribute(name: string, value: string) {
		this.attributes.set(name, value);
	}
	getAttribute(name: string) {
		return this.attributes.get(name) ?? null;
	}
	append(...children: ElementStub[]) {
		this.children.push(...children);
	}
	prepend(child: ElementStub) {
		this.children.unshift(child);
	}
}

test("timeline and comparator keep an isolated fresh frame visible", () => {
	expect(isolated(undefined, 1)).toBeTrue();
	expect(isolated(undefined, 1, 1.2)).toBeFalse();
	expect(isolated(undefined, 1, 1.25)).toBeTrue();
	expect(isolated(1, 1.2, 1.4)).toBeFalse();
	expect(isolated(1, 1.3, 1.55)).toBeTrue();
	expect(isolated(1, 1.2)).toBeFalse();
	expect(isolated(1, 1.3)).toBeTrue();
	const old = globalThis.document;
	Object.assign(globalThis, {
		document: { createElementNS: (_namespace: string, name: string) => new ElementStub(name) },
	});
	try {
		const { svg } = drawTimeline(
			800,
			[
				{ at: 0, video: 100, audio: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
				{ at: 0.1, video: 100, audio: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
				{ at: 1, video: 100, audio: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
			],
			[],
			-1,
			2,
			[],
			[],
		);
		const dots = Array.from(svg.children).filter((child) => child.getAttribute("class") === "dot video");
		expect(dots).toHaveLength(2);
		const timelinePath = Array.from(svg.children).find((child) => child.getAttribute("class") === "series video");
		expect(timelinePath?.getAttribute("d")?.startsWith("M")).toBeTrue();
		expect(timelinePath?.getAttribute("d")?.match(/M/g)).toHaveLength(2);
		const comparison = drawComparator(
			[
				{
					label: "A",
					rows: [
						{ at: 0, video: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
						{ at: 0.1, video: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
						{ at: 1, video: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
						{ at: 1.9, video: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
						{ at: 2.05, video: 100, sync: 0, fresh: true, steady: true, size: "1280×720", height: 720 },
					],
					end: 2,
					link: [
						{ from: 0, to: 0.5, bps: 2e6, drops: 0 },
						{ from: 0.5, to: 1, bps: 3e6, drops: 0 },
						{ from: 1, to: 2, bps: 2.5e6, drops: 0 },
					],
					still: [],
					bands: [],
				},
			] as never,
			800,
			-1,
		);
		// Two isolated points in [start, end] (at=1 and at=1.9 whose successor at=2.05 is clipped past end)
		// across video delay + lip sync = 4 dots, and zero stray dots on the 3 wire-rate step intervals.
		expect(
			Array.from(comparison.svg.children).filter((child) => child.getAttribute("class") === "dot series-0"),
		).toHaveLength(4);
		const comparatorPath = Array.from(comparison.svg.children).find(
			(child) => child.getAttribute("class") === "series series-0",
		);
		expect(comparatorPath?.getAttribute("d")?.startsWith("M")).toBeTrue();
		expect(comparatorPath?.getAttribute("d")?.match(/M/g)).toHaveLength(3);
	} finally {
		Object.assign(globalThis, { document: old });
	}
});

test("a failed seed load clears the previous chart and table", () => {
	const chart = { hidden: false, replaceChildren() {} };
	const twin = { replaceChildren() {} };
	const tip = { hidden: false };
	let chartCleared = false;
	let twinCleared = false;
	chart.replaceChildren = () => {
		chartCleared = true;
	};
	twin.replaceChildren = () => {
		twinCleared = true;
	};
	clearFailedLoad(chart, twin, tip);
	expect(chart.hidden).toBeTrue();
	expect(chartCleared).toBeTrue();
	expect(twinCleared).toBeTrue();
	expect(tip.hidden).toBeTrue();
});
