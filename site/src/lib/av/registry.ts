// Declarative A/V metric tables shared with Python consumers.
import { parse } from "smol-toml";
import type { AnyRun, Table } from "@/lib/data";
import schema from "../../../../profiles/av/schema.toml?raw";

const registry = parse(schema) as unknown as {
	tables: { id: string; label: string }[];
	metrics: Record<string, { table: string }>;
};
export const EPOCHS: Record<number, number> = { 1: 14, 2: 15 };
export const STAGED = 2;
export function readableEpoch(epoch: number, kind: string): boolean {
	const selected = Number(process.env.BENCH_AV_EPOCH ?? 1);
	return epoch in EPOCHS && (epoch !== STAGED || (selected === STAGED && kind !== "published"));
}
export function tables(run: Pick<AnyRun, "metrics">): Table[] {
	return registry.tables
		.map(({ id, label }) => ({
			label,
			keys: Object.keys(registry.metrics).filter((key) => registry.metrics[key].table === id && run.metrics[key]),
		}))
		.filter((table) => table.keys.length);
}
export const TABLES: Table[] = tables({
	metrics: Object.fromEntries(Object.keys(registry.metrics).map((key) => [key, {} as never])),
});
