// Declarative A/V metric tables shared with Python consumers.
import { parse } from "smol-toml";
import type { AnyRun, Table } from "@/lib/data";
import epochs from "../../../../profiles/av/epochs.toml?raw";
import schema from "../../../../profiles/av/schema.toml?raw";

const listed = parse(epochs) as unknown as {
	active: number;
	staged?: number;
	epochs: Record<string, { schema_version: number }>;
};
const registry = parse(schema) as unknown as {
	tables: { id: string; label: string }[];
	metrics: Record<string, { table: string; order?: number; since_schema?: number }>;
};
export const EPOCHS: Record<number, number> = Object.fromEntries(
	Object.entries(listed.epochs).map(([epoch, { schema_version }]) => [epoch, schema_version]),
);
export const ACTIVE = listed.active;
export const STAGED = listed.staged;
export function readableEpoch(epoch: number, kind: string): boolean {
	const selected = Number(process.env.BENCH_AV_EPOCH ?? ACTIVE);
	return epoch in EPOCHS && (epoch !== STAGED || (selected === STAGED && kind !== "published"));
}
export function tables(run: Pick<AnyRun, "metrics" | "schema_version">): Table[] {
	return registry.tables
		.map(({ id, label }) => ({
			label,
			keys: Object.keys(registry.metrics)
				.filter(
					(key) =>
						(registry.metrics[key].since_schema ?? 1) <= run.schema_version &&
						registry.metrics[key].table === id &&
						run.metrics[key],
				)
				.sort((a, b) => (registry.metrics[a].order ?? Infinity) - (registry.metrics[b].order ?? Infinity)),
		}))
		.filter((table) => table.keys.length);
}
export const TABLES: Table[] = tables({
	schema_version: EPOCHS[ACTIVE],
	metrics: Object.fromEntries(Object.keys(registry.metrics).map((key) => [key, {} as never])),
});
