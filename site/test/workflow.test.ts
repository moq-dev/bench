// Holds the workflows to the rules that keep results and secrets safe.

import { afterAll, expect, test } from "bun:test";
import {
	appendFileSync,
	cpSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	rmSync,
	symlinkSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { site } from "./fixture";

interface Step {
	name?: string;
	uses?: string;
	run?: string;
	with?: Record<string, unknown>;
}
interface Job {
	"runs-on": string[];
	if?: string;
	needs?: string;
	environment?: string;
	permissions?: unknown;
	steps: Step[];
}

const folder = join(site, "../.github/workflows");
const workflows = await Promise.all(
	readdirSync(folder).map(async (name) => ({
		name,
		value: Bun.YAML.parse(await Bun.file(join(folder, name)).text()) as {
			on: Record<string, unknown>;
			permissions: unknown;
			defaults: unknown;
			concurrency: unknown;
			jobs: Record<string, Job>;
		},
	})),
);
const found = workflows.find(({ name }) => name === "bench.yml");
if (!found) throw new Error("no bench.yml");
const { jobs, ...bench } = found.value;
const secrets = (value: unknown) => [
	...new Set([...JSON.stringify(value ?? null).matchAll(/secrets\.(\w+)/g)].map(([, name]) => name)),
];

test("nothing starts from a pull request, a push or a schedule", () => {
	for (const { name, value } of workflows) expect([name, Object.keys(value.on)]).toEqual([name, ["workflow_dispatch"]]);
});

test("everything runs for main of this repository only", () => {
	for (const name of ["measure", "upload"]) {
		expect(jobs[name].if).toContain("github.repository == 'moq-dev/bench'");
		expect(jobs[name].if).toContain("github.ref == 'refs/heads/main'");
	}
	for (const [name, needs] of [
		["build", "upload"],
		["deploy", "build"],
	]) {
		expect(jobs[name]).toMatchObject({ needs, if: `!cancelled() && needs.${needs}.result == 'success'` });
	}
});

test("measuring shares no machine with any later job", () => {
	expect(jobs.measure["runs-on"]).not.toContain("deploy");
	const { measure: _, ...later } = jobs;
	expect(Object.keys(later)).toEqual(["upload", "build", "deploy"]);
	for (const [name, job] of Object.entries(later)) {
		expect([name, job["runs-on"]]).toEqual([name, ["self-hosted", "deploy"]]);
	}
});

test("GITHUB_TOKEN only reads, and checkouts do not keep it", () => {
	for (const { value } of workflows) {
		expect(value.permissions).toEqual({ contents: "read" });
		for (const job of Object.values(value.jobs)) {
			expect(job.permissions).toBeUndefined();
			for (const step of job.steps.filter((each) => each.uses)) {
				expect(step.uses).toMatch(/@[0-9a-f]{40}$/);
				if (step.uses?.startsWith("actions/checkout@")) {
					expect(step.with).toEqual({ "persist-credentials": false });
				}
			}
		}
	}
});

test("each job names only the secrets it needs, behind the publish environment", () => {
	expect(secrets(bench)).toEqual([]);
	expect(Object.fromEntries(Object.entries(jobs).map(([name, job]) => [name, secrets(job)]))).toEqual({
		measure: [],
		upload: ["BUNDLE_KEY", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"],
		build: [],
		deploy: ["CLOUDFLARE_API_TOKEN"],
	});
	for (const [name, job] of Object.entries(jobs)) {
		expect([name, job.environment]).toEqual([name, secrets(job).length ? "publish" : undefined]);
	}
	// Packages from a registry never run beside the token that can write results.
	expect(JSON.stringify(jobs.upload.steps)).not.toMatch(/\b(bun|npm|npx|go|cargo|pip|uv)\b/);
});

test("a run is never cut short", () => {
	expect(bench.concurrency).toEqual({ group: "bench", "cancel-in-progress": false });
});

const temp = mkdtempSync(join(tmpdir(), "bench-workflow-"));
afterAll(() => rmSync(temp, { recursive: true }));

/** Run one step's own script as GitHub would, with the tools from this shell instead of a nested one. */
async function step(job: string, name: string, cwd: string, env: Record<string, string>) {
	const script = jobs[job].steps.find((each) => each.name === name)?.run;
	if (!script) throw new Error(`${job} has no step named ${name}`);
	// GitHub's meaning of this setting. Without it, a pipe hides a failure.
	expect(bench.defaults).toEqual({ run: { shell: "bash" } });
	const bin = join(temp, "bin");
	mkdirSync(bin, { recursive: true });
	writeFileSync(
		join(bin, "nix"),
		`#!/usr/bin/env bash
while [ "$1" != --command ]; do shift; done
shift
exec "$@"
`,
		{ mode: 0o755 },
	);
	const child = Bun.spawn(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], {
		cwd,
		env: { PATH: `${bin}:${process.env.PATH}`, ...env },
		stdout: "pipe",
		stderr: "pipe",
	});
	const output = `${await new Response(child.stdout).text()}${await new Response(child.stderr).text()}`;
	return { ok: (await child.exited) === 0, output };
}

test("a run reaches the upload sealed, and only the one that was measured opens", async () => {
	const key = await Bun.$`age-keygen`.quiet().text();
	const recipient = (await Bun.$`age-keygen -y < ${new Response(key)}`.text()).trim();
	const RUN_ID = "2027-01-05T0312Z-adc5a46";

	async function seal(machine: string, body: string, run = RUN_ID) {
		const root = join(temp, machine);
		await Bun.write(join(root, `bench-runs/${RUN_ID}/index.json`), body);
		await Bun.write(join(root, "temp/host.json"), "{}");
		const env = { HOME: root, RUNNER_TEMP: join(root, "temp"), GITHUB_OUTPUT: join(root, "output") };
		const { ok } = await step("measure", "Seal the run", root, { ...env, RUN_ID: run, BUNDLE_RECIPIENT: recipient });
		const output = ok ? readFileSync(env.GITHUB_OUTPUT, "utf8") : "";
		return { ok, file: join(root, "temp/run.tar.age"), sha256: output.match(/^sha256=([0-9a-f]{64})\n$/)?.[1] ?? "" };
	}
	async function open(machine: string, file: string, sha256: string) {
		const root = join(temp, machine);
		mkdirSync(root);
		cpSync(file, join(root, "run.tar.age"));
		const env = { RUNNER_TEMP: root, SHA256: sha256, BUNDLE_KEY: key };
		const { ok } = await step("upload", "Open the run, if it is the one that was measured", root, env);
		return { ok, files: readdirSync(root).sort(), index: join(root, "run", RUN_ID, "index.json") };
	}

	const measured = await seal("measured", "the real numbers");
	expect(measured.ok).toBeTrue();
	expect(readFileSync(measured.file).includes("the real numbers")).toBeFalse();
	const opened = await open("opened", measured.file, measured.sha256);
	expect(opened.ok).toBeTrue();
	expect(readFileSync(opened.index, "utf8")).toBe("the real numbers");

	// Anyone can seal a run, since that key is public. The hash is what tells them apart.
	const other = await seal("other", "better numbers");
	expect(other.ok).toBeTrue();
	expect(await open("swapped", other.file, measured.sha256)).toMatchObject({ ok: false, files: ["run.tar.age"] });
	appendFileSync(measured.file, "x");
	expect(await open("damaged", measured.file, measured.sha256)).toMatchObject({ ok: false, files: ["run.tar.age"] });
	// Half a pipe is no run.
	expect((await seal("missing", "", "another-run")).ok).toBeFalse();
});

test("a link in the built site stops the deploy", async () => {
	const root = join(temp, "linked");
	await Bun.write(join(root, "site/dist/index.html"), "");
	const name = "Refuse links in the built site";
	expect((await step("deploy", name, root, {})).ok).toBeTrue();
	symlinkSync("/etc/passwd", join(root, "site/dist/notes.txt"));
	expect(await step("deploy", name, root, {})).toMatchObject({ ok: false, output: "site/dist/notes.txt\n" });
});
