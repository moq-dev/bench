// The film each run plays. Its license asks for the credit wherever a recording does.

import type { Run } from "./data";

export interface Clip {
	title: string;
	href: string;
}

const CLIPS: Record<string, Clip> = {
	sintel: { title: "Sintel", href: "https://durian.blender.org/" },
	"tears-of-steel": { title: "Tears of Steel", href: "https://mango.blender.org/" },
};

/** Epoch 1 ran before runs named their clip, and played Sintel. */
export function clip(run: Pick<Run, "run_id" | "clip">): Clip {
	const name = run.clip ?? "sintel";
	const found = CLIPS[name];
	if (!found) throw new Error(`${run.run_id}: unknown clip ${name}`);
	return found;
}
