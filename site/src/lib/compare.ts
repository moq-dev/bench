import type { Mode, Run } from "./data";
import { wire } from "./timeline";

export function comparison(run: Run, key: string) {
	const [suite, scenario] = key.split("/");
	const stacks = Object.entries(run.adapters)
		.map(([id, adapter]) => ({ id, label: adapter.label }))
		.sort((a, b) => a.label.localeCompare(b.label, "en", { sensitivity: "base" }));
	const modes = (["sender", "receiver"] as const)
		.map((mode) => ({
			mode,
			stacks: stacks.filter(({ id }) => run.cells[`${id}/${suite}/${scenario}/${mode}`]?.status === "ok"),
		}))
		.filter(({ stacks: available }) => available.length >= 2);
	return {
		suite,
		scenario,
		modes,
		seeds: run.seeds,
		base: run.base,
		warmup: run.warmup_s,
		duration: run.scenarios[key].duration_s,
	};
}

export type Comparison = ReturnType<typeof comparison>;

export function select(config: Comparison, query: URLSearchParams) {
	const requestedMode = query.get("mode");
	const validMode = requestedMode === "sender" || requestedMode === "receiver" ? requestedMode : undefined;
	const group = validMode ? config.modes.find(({ mode }) => mode === validMode) : config.modes[0];
	if (!group) return;
	const { mode, stacks } = group;
	const requestedA = stacks.find(({ id }) => id === query.get("a"));
	const requestedB = stacks.find(({ id }) => id === query.get("b"));
	const a = requestedA ?? stacks.find((stack) => stack !== requestedB) ?? stacks[0];
	const b = requestedB && requestedB.id !== a.id ? requestedB : stacks.find(({ id }) => id !== a.id);
	if (!a || !b) return;
	const seed = config.seeds.find((value) => String(value) === query.get("seed")) ?? config.seeds[0];
	const pair = [a, b].map((stack) => ({
		...stack,
		folder: `${config.base}${stack.id}/${config.suite}/${config.scenario}/${mode}/${seed}/`,
		href: `/${config.suite}/${config.scenario}/${mode}/${stack.id}/`,
	}));
	return { mode, seed, stacks, pair };
}

/** Convert cumulative qdisc samples to rates and drop counts in the media direction. */
export function intervals(text: string, mode: Mode, warmup: number) {
	return wire(text, warmup, mode === "sender" ? "up" : "down");
}
