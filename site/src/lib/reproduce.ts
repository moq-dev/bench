import type { Suite } from "./data";

/** The evidence key is also the runner's selection, in its own suite's order. */
export function command(suite: Suite, path: string, seed: number) {
	const parts = path.split("/");
	const voice = suite === "voice";
	const [adapter, group, scenario, mode] = parts;
	if (
		parts.some((part) => !/^[a-z0-9][a-z0-9_-]*$/.test(part)) ||
		(voice
			? parts.length !== 3 || scenario !== "sender"
			: parts.length !== 4 || !["sender", "receiver"].includes(mode)) ||
		!Number.isSafeInteger(seed) ||
		seed < 1
	)
		throw new Error("Invalid cell selection");
	const selection = voice ? `--profile ${group}` : `--suite ${group} --scenario ${scenario} --mode ${mode}`;
	const output = voice
		? `.tmp/reproduce/${adapter}/${group}/${scenario}/${seed}`
		: `.tmp/reproduce/${adapter}/${group}/${scenario}/${mode}/${seed}`;
	return `nix develop --command python3 -m runner${voice ? ".voice" : ""} ${output} --adapter ${adapter} ${selection} --seed ${seed}`;
}

export async function hashes(
	folder: string,
	manifest: Record<string, { sha256: string }> | undefined,
	profile: ArrayBuffer,
	report: ArrayBuffer,
) {
	async function verify(name: string, data: ArrayBuffer) {
		const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
		const digest = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
		if (manifest && manifest[folder + name]?.sha256 !== digest) throw new Error(`${name} does not match files.json`);
		return digest;
	}
	const [profileHash] = await Promise.all([verify("profile.toml", profile), verify("report.json", report)]);
	const corpus = JSON.parse(new TextDecoder().decode(report)).corpus_manifest_sha256;
	if (corpus != null && (typeof corpus !== "string" || !/^[0-9a-f]{64}$/.test(corpus)))
		throw new Error("Invalid corpus hash");
	return { profile: profileHash, corpus: corpus ?? "Not recorded in this report" };
}
