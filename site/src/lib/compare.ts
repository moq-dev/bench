import type { Mode, Run } from "./data";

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
	const group = config.modes.find(({ mode }) => mode === query.get("mode")) ?? config.modes[0];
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
export function intervals(text: string, mode: Mode, warmup: number, origin = 0) {
	const raw = text
		.trim()
		.split("\n")
		.filter(Boolean)
		.map((line) => {
			const row = JSON.parse(line);
			const sample = row[mode === "sender" ? "up" : "down"];
			const queues = sample?.qdiscs as { bytes: number; drops: number }[] | undefined;
			const bytes = queues ? queues[0]?.bytes : sample?.bytes;
			const drops = queues ? queues.reduce((sum, queue) => sum + queue.drops, 0) : sample?.drops;
			if (
				!Number.isFinite(row.time_ms) ||
				!Number.isSafeInteger(bytes) ||
				bytes < 0 ||
				!Number.isSafeInteger(drops) ||
				drops < 0
			)
				throw new Error("Invalid wire sample");
			return { time: Number(row.time_ms), bytes: Number(bytes), drops: Number(drops) };
		});
	// Current runners expose the monotonic clock. The link-series format is origin-relative,
	// so accept both while the m0 runner rolls out.
	const offset = origin > 0 && raw[0]?.time > origin / 2 ? origin : 0;
	const samples = raw.map((sample) => ({ ...sample, time: sample.time - offset }));
	if (samples.length < 2) throw new Error("Incomplete wire series");
	return samples.slice(1).map((sample, index) => {
		const previous = samples[index];
		const elapsed = sample.time - previous.time;
		if (elapsed <= 0 || sample.bytes < previous.bytes || sample.drops < previous.drops)
			throw new Error("Decreasing wire counters");
		return {
			from: previous.time / 1000 - warmup,
			to: sample.time / 1000 - warmup,
			bps: (8000 * (sample.bytes - previous.bytes)) / elapsed,
			drops: sample.drops - previous.drops,
		};
	});
}
