// What `profiles/voice` says about the epochs, and about a run published before it carried its own tables.

import { parse } from "smol-toml";
import type { AnyRun, Table } from "@/lib/data";
import epochs from "../../../../profiles/voice/epochs.toml?raw";
import schema from "../../../../profiles/voice/schema.toml?raw";

const listed = parse(epochs) as unknown as {
	active: number;
	staged?: number;
	epochs: Record<string, { schema_version: number }>;
};
const registry = parse(schema) as unknown as {
	tables: { id: string; label: string }[];
	metrics: Record<string, { table: string }>;
};

/** The schema version that each epoch's runs have. */
export const EPOCHS: Record<number, number> = Object.fromEntries(
	Object.entries(listed.epochs).map(([epoch, { schema_version }]) => [epoch, schema_version]),
);

/** The epoch being rehearsed, if any. */
export const STAGED = listed.staged;

/** Whether to show an epoch's run: a staged one only when `BENCH_VOICE_EPOCH` selects it, and never as published. `readable_epoch` in `grader/voice/registry.py` is the same rule. */
export function readableEpoch(epoch: number, kind: string): boolean {
	const selected = Number(process.env.BENCH_VOICE_EPOCH ?? listed.active);
	return epoch in EPOCHS && (epoch !== STAGED || (selected === STAGED && kind !== "published"));
}

/** Lay out the metrics that a run has, in reading order. */
export function tables(run: Pick<AnyRun, "metrics">): Table[] {
	return registry.tables
		.map(({ id, label }) => ({
			label,
			keys: Object.keys(registry.metrics).filter((key) => registry.metrics[key].table === id && run.metrics[key]),
		}))
		.filter((table) => table.keys.length);
}
