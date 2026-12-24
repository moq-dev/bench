// Holds the workflows to the rules that keep results and secrets safe.

import { expect, test } from "bun:test";
import { readdirSync } from "node:fs";
import { join } from "node:path";
import { site } from "./fixture";

interface Job {
	"runs-on": string[];
	if?: string;
	needs?: string;
	environment?: string;
	permissions?: unknown;
	steps: { uses?: string; run?: string }[];
}

const folder = join(site, "../.github/workflows");
const workflows = await Promise.all(
	readdirSync(folder).map(async (name) => ({
		name,
		value: Bun.YAML.parse(await Bun.file(join(folder, name)).text()) as {
			on: Record<string, unknown>;
			permissions: unknown;
			env?: unknown;
			concurrency: unknown;
			jobs: Record<string, Job>;
		},
	})),
);
const { jobs, ...bench } = workflows.find(({ name }) => name === "bench.yml")?.value ?? {
	jobs: {} as Record<string, Job>,
};
const secrets = (value: unknown) =>
	[...JSON.stringify(value ?? null).matchAll(/secrets\.(\w+)/g)].map(([, name]) => name);

test("nothing starts from a pull request, a push or a schedule", () => {
	for (const { name, value } of workflows) expect([name, Object.keys(value.on)]).toEqual([name, ["workflow_dispatch"]]);
});

test("every job runs on our own host, for main of this repository only", () => {
	for (const [name, job] of Object.entries(jobs)) {
		expect([name, job["runs-on"]]).toEqual([name, ["self-hosted", "public-async", "azure-x64"]]);
		// `upload` runs only after `measure`, which has the check.
		const guard = job.if ?? jobs[job.needs ?? ""].if;
		expect(guard).toContain("github.repository == 'moq-dev/bench'");
		expect(guard).toContain("github.ref == 'refs/heads/main'");
	}
	expect(jobs.upload.if).toBeUndefined();
	expect(jobs.upload.needs).toBe("measure");
});

test("GITHUB_TOKEN only reads, and checkouts do not keep it", () => {
	expect(workflows).not.toBeEmpty();
	for (const { value } of workflows) {
		expect(value.permissions).toEqual({ contents: "read" });
		for (const job of Object.values(value.jobs)) {
			expect(job.permissions).toBeUndefined();
			for (const step of job.steps.filter((each) => each.uses)) {
				expect(step).toMatchObject({
					uses: expect.stringMatching(/@[0-9a-f]{40}$/),
					with: { "persist-credentials": false },
				});
			}
		}
	}
});

test("only jobs behind the publish environment see a secret, and never the one that measures", () => {
	expect(secrets(bench)).toEqual([]);
	expect(secrets(jobs.measure)).toEqual([]);
	expect(jobs.measure.environment).toBeUndefined();
	for (const [name, { steps, ...job }] of Object.entries(jobs)) {
		expect([name, secrets(job)]).toEqual([name, []]);
		if (secrets(steps).length) expect([name, job.environment]).toEqual([name, "publish"]);
	}
	expect(new Set(secrets(jobs))).toEqual(new Set(["R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "CLOUDFLARE_API_TOKEN"]));
});

test("a run is never cut short or uploaded as a public artifact", () => {
	expect(bench).toMatchObject({ concurrency: { group: "bench", "cancel-in-progress": false } });
	expect(JSON.stringify(jobs)).not.toContain("upload-artifact");
});
