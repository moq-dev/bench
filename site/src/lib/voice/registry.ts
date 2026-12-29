// What `profiles/voice` says about the epochs, and about a run published before it carried its own tables.

import { parse } from "smol-toml";
import type { AnyRun, Table } from "@/lib/data";
import epochs from "../../../../profiles/voice/epochs.toml?raw";
import schema from "../../../../profiles/voice/schema.toml?raw";

const listed = parse(epochs) as unknown as { epochs: Record<string, { schema_version: number }> };
const registry = parse(schema) as unknown as {
	tables: { id: string; label: string }[];
	metrics: Record<string, { table: string }>;
};

/** The schema version that each epoch's runs have. */
export const EPOCHS: Record<number, number> = Object.fromEntries(
	Object.entries(listed.epochs).map(([epoch, { schema_version }]) => [epoch, schema_version]),
);

/** Lay out the metrics that a run has, in reading order. */
export function tables(run: Pick<AnyRun, "metrics">): Table[] {
	return registry.tables
		.map(({ id, label }) => ({
			label,
			keys: Object.keys(registry.metrics).filter((key) => registry.metrics[key].table === id && run.metrics[key]),
		}))
		.filter((table) => table.keys.length);
}
