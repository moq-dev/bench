// Holds the workflows to the rules that keep results and secrets safe.

import { afterAll, expect, test } from "bun:test";
import {
	appendFileSync,
	chmodSync,
	cpSync,
	existsSync,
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
import { KNOWN } from "@/lib/data";
import { site } from "./fixture";

interface Step {
	id?: string;
	name?: string;
	uses?: string;
	run?: string;
	if?: string;
	with?: Record<string, unknown>;
	env?: Record<string, string>;
	"continue-on-error"?: boolean;
}
interface Job {
	"runs-on": string | string[];
	outputs?: Record<string, string>;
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
			"run-name": string;
			env: Record<string, string>;
			concurrency: unknown;
			jobs: Record<string, Job>;
		},
	})),
);
const found = workflows.find(({ name }) => name === "bench.yml");
if (!found) throw new Error("no bench.yml");
const { jobs, ...bench } = found.value;
/** The scripts that measure and upload, which come from the checked-out commit instead of from main. */
const ci = join(site, "../publish/ci");
const stages = Object.fromEntries(["measure", "upload"].map((job) => [job, readFileSync(join(ci, job), "utf8")]));
/** The suite that each cron measures. */
const SCHEDULED: Record<string, string> = { "0 8 1 * *": "av", "0 8 2 * *": "voice" };
const secrets = (value: unknown) => [
	...new Set([...JSON.stringify(value ?? null).matchAll(/secrets\.(\w+)/g)].map(([, name]) => name)),
];

test("nothing starts from a pull request or a push, and only a suite's own monthly schedule publishes by itself", () => {
	for (const { name, value } of workflows) {
		const allowed = name === "bench.yml" ? ["schedule", "workflow_dispatch"] : ["workflow_dispatch"];
		expect([name, Object.keys(value.on).sort()]).toEqual([name, allowed]);
	}
	const crons = (bench.on.schedule as { cron: string }[]).map(({ cron }) => cron);
	for (const cron of crons) expect(cron).toMatch(/^\d+ \d+ ([1-9]|1\d|2[0-8]) \* \*$/);
	// A schedule has no inputs, so its cron alone names the suite, the same one everywhere.
	for (const value of [bench.env.SUITE, bench["run-name"]]) {
		const named = [...value.matchAll(/github\.event\.schedule == '([^']+)' && '(\w+)'/g)];
		expect(named.map(([, cron, suite]) => [cron, suite])).toEqual(crons.map((cron) => [cron, SCHEDULED[cron]]));
	}
	// Both dispatches and schedules reach every step that measures and publishes.
	expect(bench["run-name"]).toStartWith(`\${{ inputs.action || 'run' }} `);
	expect(JSON.stringify(jobs)).not.toContain("inputs.action == 'run'");
	expect(JSON.stringify(jobs)).not.toContain("inputs.suite");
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

test("only a rehearsed commit is measured and uploaded, and the site always comes from main", () => {
	const checkout = (job: string) => {
		const [first, ...rest] = jobs[job].steps;
		expect(first.uses).toStartWith("actions/checkout@");
		expect(rest.filter((each) => each.uses?.startsWith("actions/checkout@"))).toEqual([]);
		return first.with ?? {};
	};
	/** The commit or branch that a job checks out. GitHub's operators mean the same in JavaScript here. */
	const ref = (job: string, action: string | undefined, measured?: string) => {
		const [, expression] = String(checkout(job).ref).match(/^\$\{\{ ([^{}]+) \}\}$/s) ?? [];
		const evaluate = new Function("inputs", "github", "needs", `return ${expression}`);
		return evaluate({ action }, { sha: "main" }, { measure: { outputs: { commit: measured } } });
	};
	const release = "refs/heads/release/bench";
	// A schedule has no inputs.
	for (const action of [undefined, "run"]) {
		expect(ref("measure", action)).toBe(release);
		expect(ref("upload", action, "measured")).toBe("measured");
		// Running every job again skips `measure`, so it names no commit.
		expect(ref("upload", action)).toBe(release);
	}
	expect(ref("measure", "rehearse")).toBe("main");
	for (const action of ["publish", "deploy"]) expect(ref("upload", action)).toBe("main");
	for (const job of ["build", "deploy"]) expect(checkout(job).ref).toBe("refs/heads/main");
	expect(jobs.measure.outputs?.commit).toBe(`\${{ steps.name.outputs.commit }}`);
});

test("a commit outside main never runs", async () => {
	const origin = join(temp, "origin");
	const clone = join(temp, "clone");
	mkdirSync(origin);
	const git = (cwd: string, ...args: string[]) =>
		Bun.$`git -c user.name=test -c user.email=test@example.com ${args}`
			.cwd(cwd)
			.env({ PATH: process.env.PATH })
			.quiet()
			.text();
	const commit = (name: string) => git(origin, "commit", "--quiet", "--allow-empty", "-m", name);
	await git(origin, "init", "--quiet", "-b", "main");
	await commit("released");
	await git(origin, "branch", "release/bench");
	await commit("newer");
	await git(origin, "checkout", "--quiet", "-b", "diverged", "release/bench");
	await commit("diverged");
	await git(temp, "clone", "--quiet", origin, clone);
	const name = "Refuse a commit that main does not contain";
	for (const job of ["measure", "upload"]) {
		// Before anything of the checkout runs, and on its whole history.
		expect(jobs[job].steps[1].name).toBe(name);
		expect(jobs[job].steps[1].if).toBeUndefined();
		expect(jobs[job].steps[0].with?.["fetch-depth"]).toBe(0);
		for (const [branch, ok] of [
			["main", true],
			["release/bench", true],
			["diverged", false],
		] as const) {
			await git(clone, "checkout", "--quiet", "--detach", `origin/${branch}`);
			expect([job, branch, (await step(job, name, clone, {})).ok]).toEqual([job, branch, ok]);
		}
	}
	await git(clone, "checkout", "--quiet", "--detach", "origin/release/bench");
	const output = join(temp, "named");
	expect(
		(await step("measure", "Name the run after its start and commit", clone, { GITHUB_OUTPUT: output })).ok,
	).toBeTrue();
	const head = (await git(clone, "rev-parse", "HEAD")).trim();
	expect(readFileSync(output, "utf8")).toMatch(
		new RegExp(`^run_id=\\d{4}-\\d\\d-\\d\\dT\\d{4}Z-${head.slice(0, 7)}\\ncommit=${head}\\n$`),
	);
});

test("main's workflow can drive an older release", async () => {
	// Older commits have exactly these stages and inputs. Before changing any, read the cutover rule in publish/README.md.
	const run = `\${{ steps.name.outputs.run_id }}`;
	const r2 = ["R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"];
	const contract = {
		measure: [["prepare"], ["build"], ["netns"], ["host"], ["run", "RUN_ID"], ["check", "RUN_ID"], ["seal", "RUN_ID"]],
		upload: [["prepare"], ["open", "BUNDLE_KEY"], ["publish", ...r2], ["pull", ...r2], ["summarize", "RUN_ID"]],
	};
	expect(Object.keys(bench.env)).toEqual(["SUITE"]);
	expect((jobs.measure as { env?: object }).env).toEqual({
		REHEARSAL_EPOCH: `\${{ inputs.action == 'rehearse' && inputs.epoch || '' }}`,
		BUNDLE_RECIPIENT: `\${{ vars.BUNDLE_RECIPIENT }}`,
	});
	for (const each of jobs.measure.steps) expect(each.env?.RUN_ID ?? run).toBe(run);
	// These need nothing from the checkout.
	const inline = {
		measure: ["Refuse a commit that main does not contain", "Name the run after its start and commit"],
		upload: ["Refuse a commit that main does not contain", "Accept only what this workflow measured on main"],
	};
	for (const job of ["measure", "upload"] as const) {
		const steps = jobs[job].steps.filter((each) => each.run);
		const staged = steps.filter((each) => !inline[job].includes(each.name ?? ""));
		expect(staged.map((each) => [each.run, ...Object.keys(each.env ?? {})])).toEqual(
			contract[job].map(([stage, ...env]) => [`publish/ci/${job} ${stage}`, ...env]),
		);
		expect(steps.length - staged.length).toBe(inline[job].length);
		const defined = [...stages[job].matchAll(/^([\w-]+)\)$/gm)].map(([, stage]) => stage);
		expect(defined).toEqual(contract[job].map(([stage]) => stage));
		for (const args of [[], ["other"]]) {
			expect((await Bun.$`${join(ci, job)} ${args}`.quiet().nothrow()).exitCode).toBe(2);
		}
	}
});

test("a finished run is never replaced by measuring again", () => {
	expect(jobs.measure.if).toContain(" && github.run_attempt == 1");
	// An interrupted upload is still repeated alone.
	expect(jobs.upload.if).toContain("github.run_attempt > 1");
});

test("only measuring runs on our own machine", () => {
	expect(jobs.measure["runs-on"]).toContain("self-hosted");
	const { measure: _, ...later } = jobs;
	expect(Object.keys(later)).toEqual(["upload", "build", "deploy"]);
	for (const [name, job] of Object.entries(later)) expect([name, job["runs-on"]]).toEqual([name, "ubuntu-24.04"]);
});

test("each job reads the very artifact that the job before it uploaded", () => {
	const using = (job: string, action: string) =>
		jobs[job].steps.filter((each) => each.uses?.startsWith(`actions/${action}-artifact@`));
	for (const [from, to] of [
		["measure", "upload"],
		["upload", "build"],
		["build", "deploy"],
	]) {
		const [sent, ...again] = using(from, "upload");
		// Only the machine that measures is wiped with the run on it, so it sends the same file again if that failed.
		const { "continue-on-error": tolerated, id, ...upload } = sent;
		expect([from, tolerated ?? false]).toEqual([from, from === "measure"]);
		const second = {
			...upload,
			id: "resealed",
			if: `!cancelled() && steps.${id}.outcome == 'failure'`,
			...(from === "measure" && { with: { ...upload.with, overwrite: false } }),
		};
		expect(again).toEqual(tolerated ? [second] : []);
		expect(jobs[from].outputs?.artifact).toBe(
			`\${{ ${[...again, sent].map((each) => `steps.${each.id}.outputs.artifact-id`).join(" || ")} }}`,
		);
		// A name could be taken over by a later artifact. An ID can't.
		const [download, ...earlier] = using(to, "download");
		expect(download.with).toEqual({
			"artifact-ids": `\${{ needs.${from}.outputs.artifact }}`,
			path: expect.any(String),
		});
		expect(earlier.map((each) => each.if)).toEqual(
			to === "upload"
				? [
						"github.run_attempt > 1 && inputs.action != 'publish' && inputs.action != 'deploy' && inputs.action != 'rehearse' && needs.measure.result != 'success'",
						"inputs.action == 'publish'",
					]
				: [],
		);
	}
});

test("a finished run is kept even if its check fails, and nothing else is", () => {
	const measured = jobs.measure.steps.findIndex((each) => each.id === "measured");
	expect(jobs.measure.steps[measured - 1].name).toBe("Describe this host");
	const after = jobs.measure.steps.slice(measured + 1);
	expect(after.map((each) => [each.id, each.if])).toEqual([
		[undefined, undefined],
		["seal", "!cancelled() && steps.measured.outcome == 'success'"],
		["sealed", "!cancelled() && steps.seal.outcome == 'success'"],
		["resealed", "!cancelled() && steps.sealed.outcome == 'failure'"],
	]);
});

test("only this workflow's runs of main can be published later", async () => {
	const steps = jobs.upload.steps.filter((each) => each.if === "inputs.action == 'publish'");
	expect(steps.map((each) => each.name ?? each.with?.["artifact-ids"])).toEqual([
		"Accept only what this workflow measured on main",
		`\${{ inputs.measured }}`,
	]);
	const bin = join(temp, "gh");
	mkdirSync(bin);
	expect(steps[1].with?.repository).toBe(`\${{ github.repository }}`);
	expect(steps[1].with?.["run-id"]).toBe(`\${{ steps.${steps[0].id}.outputs.run_id }}`);
	const output = join(bin, "output");
	const accepts = async (run: object, overrides = {}, id = "42") => {
		const artifact = { name: "run", expired: false, workflow_run: { id: 17 }, ...overrides };
		writeFileSync(
			join(bin, "gh"),
			`#!/usr/bin/env bash
case "$2" in
  repos/moq-dev/bench/actions/artifacts/42) jq -r "$4" <<< '${JSON.stringify(artifact)}' ;;
  repos/moq-dev/bench/actions/runs/17) jq -r "$4" <<< '${JSON.stringify(run)}' ;;
  *) exit 1 ;;
esac
`,
			{ mode: 0o755 },
		);
		const env = { GITHUB_REPOSITORY: "moq-dev/bench", ARTIFACT: id, GITHUB_OUTPUT: output };
		return (await step("upload", steps[0].name ?? "", temp, env, bin)).ok;
	};
	const run = {
		path: ".github/workflows/bench.yml",
		head_branch: "main",
		head_repository: { full_name: "moq-dev/bench" },
	};
	expect(await accepts(run)).toBeTrue();
	expect(readFileSync(output, "utf8")).toBe("run_id=17\n");
	expect(await accepts(run, { name: "data" })).toBeFalse();
	expect(await accepts(run, { expired: true })).toBeFalse();
	expect(await accepts(run, { workflow_run: null })).toBeFalse();
	expect(await accepts(run, {}, "42,43")).toBeFalse();
	for (const other of [
		{ path: ".github/workflows/other.yml" },
		{ head_branch: "feature" },
		{ head_repository: { full_name: "someone/bench" } },
	]) {
		expect(await accepts({ ...run, ...other })).toBeFalse();
	}
});

test("a rehearsal is never published", () => {
	// Later jobs need `upload`, and a rehearsal is measured by a run of this workflow that `publish` would accept.
	expect(jobs.upload.if).toContain("(needs.measure.result == 'success' && inputs.action != 'rehearse' || ");
	const names = (job: string) => jobs[job].steps.flatMap((each) => each.with?.name ?? []);
	const name = `\${{ inputs.action == 'rehearse' && 'rehearsal' || 'run' }}`;
	expect(names("measure")).toEqual([name, name]);
	const taken = jobs.upload.steps.find((each) => each.with?.["run-id"]);
	expect(taken?.with?.name).toBe("run");
});

test("GITHUB_TOKEN only reads, and checkouts do not keep it", () => {
	for (const { value } of workflows) {
		expect(value.permissions).toEqual({ contents: "read" });
		for (const [name, job] of Object.entries(value.jobs)) {
			// Reading an earlier run's artifact takes one more permission to read.
			expect(job.permissions).toEqual(name === "upload" ? { contents: "read", actions: "read" } : undefined);
			for (const step of job.steps.filter((each) => each.uses)) {
				expect(step.uses).toMatch(/@[0-9a-f]{40}$/);
				if (step.uses?.startsWith("actions/checkout@")) {
					expect(step.with?.["persist-credentials"]).toBeFalse();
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
	for (const script of [JSON.stringify(jobs.upload.steps), stages.upload]) {
		expect(script).not.toMatch(/\b(bun|npm|npx|go|cargo|pip|uv)\b/);
	}
	const deploy = jobs.deploy.steps.find((each) => secrets(each).includes("CLOUDFLARE_API_TOKEN"));
	expect(deploy?.run).toContain("wrangler deploy --env live");
	expect(JSON.stringify(jobs.deploy.steps)).not.toMatch(/\b(bun|bunx|npm|npx)\b/);
});

test("each job evaluates its Nix shell once", () => {
	const scripts = Object.entries(jobs).map(([name, job]) =>
		[...job.steps.map((each) => each.run), stages[name]].join("\n"),
	);
	for (const script of scripts) {
		expect(script.match(/\bnix (?:print-dev-env|develop)\b/g)).toEqual(["nix print-dev-env"]);
	}
	const flake = readFileSync(join(site, "../flake.nix"), "utf8");
	const shells = scripts.flatMap((script) =>
		[...script.matchAll(/\bnix print-dev-env \.#([\w-]+)/g)].map(([, name]) => name),
	);
	expect(shells).toEqual(["publish", "publish", "deploy"]);
	for (const name of shells) expect(flake).toContain(`devShells.${name}`);
});

test("a run is never cut short", () => {
	expect(bench.concurrency).toEqual({ group: "bench", "cancel-in-progress": false, queue: "max" });
});

const temp = mkdtempSync(join(tmpdir(), "bench-workflow-"));
afterAll(() => rmSync(temp, { recursive: true }));

/** Run one step's own script as GitHub would, with the tools from this shell instead of a nested one, or from `bin`. */
async function step(job: string, name: string, cwd: string, env: Record<string, string>, tools = "") {
	const script = jobs[job].steps.find((each) => each.name === name)?.run;
	if (!script) throw new Error(`${job} has no step named ${name}`);
	// GitHub's meaning of this setting. Without it, a pipe hides a failure.
	expect(bench.defaults).toEqual({ run: { shell: "bash" } });
	if (env.RUNNER_TEMP) writeFileSync(join(env.RUNNER_TEMP, "bench-env"), "");
	// `cwd` stands in for the checkout, which has these scripts too.
	const local = script.replace(/^publish\/ci\//, `${ci}/`);
	const child = Bun.spawn(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", local], {
		cwd,
		env: { PATH: tools ? `${tools}:${process.env.PATH}` : process.env.PATH, ...env },
		stdout: "pipe",
		stderr: "pipe",
	});
	const output = `${await new Response(child.stdout).text()}${await new Response(child.stderr).text()}`;
	return { ok: (await child.exited) === 0, output };
}

test("a run reaches the upload sealed and whole", async () => {
	const key = await Bun.$`age-keygen`.quiet().text();
	const recipient = (await Bun.$`age-keygen -y < ${new Response(key)}`.text()).trim();
	const RUN_ID = "2027-01-05T0312Z-adc5a46";
	const measured = join(temp, "measured");
	const sealed = join(measured, "temp/run.tar.age");
	await Bun.write(join(measured, `temp/${RUN_ID}/index.json`), "the real numbers");
	await Bun.write(join(measured, "temp/host.json"), "{}");
	// The run's own checkout, which has no changes yet. A git hook sets GIT_DIR, which would point at the real one.
	await Bun.write(join(measured, ".gitignore"), "*\n");
	await Bun.$`git init --quiet`.cwd(measured).env({ PATH: process.env.PATH });

	const seal = (run: string) =>
		step("measure", "Seal the run", measured, {
			RUNNER_TEMP: join(measured, "temp"),
			RUN_ID: run,
			BUNDLE_RECIPIENT: recipient,
		});
	async function open(machine: string) {
		const root = join(temp, machine);
		mkdirSync(root);
		cpSync(sealed, join(root, "run.tar.age"));
		const { ok } = await step("upload", "Open the run", join(site, ".."), {
			RUNNER_TEMP: root,
			BUNDLE_KEY: key,
			GITHUB_OUTPUT: join(root, "output"),
		});
		return { ok, index: join(root, "run", RUN_ID, "index.json") };
	}

	expect((await seal(RUN_ID)).ok).toBeTrue();
	expect(readFileSync(sealed).includes("the real numbers")).toBeFalse();
	const opened = await open("opened");
	expect(opened.ok).toBeTrue();
	expect(readFileSync(opened.index, "utf8")).toBe("the real numbers");
	appendFileSync(sealed, "x");
	expect((await open("damaged")).ok).toBeFalse();
	// Half a pipe is no run.
	expect((await seal("another-run")).ok).toBeFalse();
	// Only this machine can tell that a run measured something other than the commit it names.
	await Bun.write(join(measured, ".gitignore"), "temp\n");
	expect(await seal(RUN_ID)).toMatchObject({ ok: false, output: "?? .gitignore\n" });
});

test("Open the run rejects unsafe members before extracting even the first file", async () => {
	const key = await Bun.$`age-keygen`.quiet().text();
	const recipient = (await Bun.$`age-keygen -y < ${new Response(key)}`.text()).trim();
	const id = "2027-01-05T0312Z-adc5a46";
	for (const [name, type] of [
		["host.json", "2"],
		[`${id}/seed`, "2"],
		[`${id}/hardlink`, "1"],
		[`${id}/pipe`, "6"],
		[`${id}/device`, "3"],
		[`${id}/./index.json`, "0"],
		["../escaped", "0"],
		["absolute", "0"],
	]) {
		const root = mkdtempSync(join(temp, "unsafe-"));
		const escaped = join(root, "escaped");
		const pack = `
import sys, tarfile
run, name, kind = sys.argv[1:]
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
    for path, tag in [(run, "5"), (run + "/index.json", "0"), ("host.json", "0"), (name, kind)]:
        if path == "host.json" and name == path and tag == "0":
            continue
        member = tarfile.TarInfo(path)
        member.type = tag.encode()
        if member.islnk() or member.issym():
            member.linkname = run + "/index.json"
        archive.addfile(member)
`;
		const path = name === "absolute" ? escaped : name;
		await Bun.$`python3 -c ${pack} ${id} ${path} ${type} | age -r ${recipient} -o ${join(root, "run.tar.age")}`;
		const output = join(root, "output");
		const opened = await step("upload", "Open the run", join(site, ".."), {
			RUNNER_TEMP: root,
			BUNDLE_KEY: key,
			GITHUB_OUTPUT: output,
		});
		expect([name, opened.ok]).toEqual([name, false]);
		expect(opened.output).toContain("run archive");
		expect(existsSync(escaped)).toBeFalse();
		expect(existsSync(join(root, "run"))).toBeFalse();
		expect(existsSync(output)).toBeFalse();
	}
});

test("a link in the built site stops the deploy", async () => {
	const root = join(temp, "linked");
	await Bun.write(join(root, "site/dist/index.html"), "");
	const name = "Refuse links in the built site";
	expect((await step("deploy", name, root, {})).ok).toBeTrue();
	symlinkSync("/etc/passwd", join(root, "site/dist/notes.txt"));
	expect(await step("deploy", name, root, {})).toMatchObject({ ok: false, output: "site/dist/notes.txt\n" });
});

test("each suite is measured, checked and uploaded as itself", async () => {
	const { suite, epoch } = (bench.on.workflow_dispatch as { inputs: Record<string, { options: string[] }> }).inputs;
	expect(epoch).toMatchObject({ type: "string" });
	expect(epoch).not.toHaveProperty("default");
	expect(bench["run-name"]).toEndWith(
		`\${{ inputs.action == 'rehearse' && inputs.suite == 'voice' && inputs.epoch && format(' epoch {0}', inputs.epoch) || '' }}`,
	);
	expect(suite.options).toEqual(Object.keys(KNOWN));
	expect(bench.env.SUITE).toStartWith(`\${{ inputs.suite || `);
	for (const scheduled of Object.values(SCHEDULED)) expect(suite.options).toContain(scheduled);
	const root = join(temp, "suites");
	await Bun.write(join(root, "bin/python3"), '#!/usr/bin/env bash\necho "$@" >&2\n');
	chmodSync(join(root, "bin/python3"), 0o755);
	mkdirSync(join(root, "run/x"), { recursive: true });
	const say = async (job: string, name: string, SUITE: string, REHEARSAL_EPOCH = "") => {
		const env = { SUITE, REHEARSAL_EPOCH, RUN_ID: "x", RUNNER_TEMP: root };
		const { ok, output } = await step(job, name, root, env, join(root, "bin"));
		expect(ok).toBeTrue();
		return output;
	};
	for (const [suite, module] of Object.entries({ av: "runner", voice: "runner.voice" })) {
		for (const selected of ["", "4"]) {
			const args = suite === "voice" && selected ? " --epoch 4" : "";
			expect(await say("measure", "Measure every cell", suite, selected)).toBe(`-m ${module}${args} ${root}/x\n`);
			expect(await say("measure", "Validate the run", suite, selected)).toBe(
				`-m publish check --suite ${suite}${args} ${root}/x\n`,
			);
		}
		expect(await say("upload", "Validate it again, upload it, then point its suite's latest at it", suite)).toBe(
			`-m publish upload --suite ${suite} ${root}/run/x/ ${root}/run/host.json\n`,
		);
	}
	for (const REHEARSAL_EPOCH of ["0", "4 --seed 1", "4.5"]) {
		const env = { SUITE: "voice", RUN_ID: "x", RUNNER_TEMP: root, REHEARSAL_EPOCH };
		for (const name of ["Measure every cell", "Validate the run"]) {
			expect((await step("measure", name, root, env, join(root, "bin"))).ok).toBeFalse();
		}
	}
	// The shell supplies JS dependencies for both suites. Only Voice warms native builds.
	expect(JSON.stringify(jobs.measure.steps) + stages.measure).not.toMatch(/\b(?:npm ci|bun install)\b/);
	const builds = [...stages.measure.matchAll(/ adapters\/([\w-]+)/g)].map(([, name]) => name);
	expect(builds).not.toBeEmpty();
	for (const name of builds) {
		expect(name).toStartWith("voice-");
		expect(existsSync(join(site, "../adapters", name))).toBeTrue();
	}
});

test("every native Voice build must succeed before measuring", async () => {
	const root = join(temp, "native");
	mkdirSync(root);
	for (const tool of ["go", "cargo"]) {
		writeFileSync(join(root, tool), '#!/usr/bin/env bash\n[[ "$*" != *"$FAIL"* ]]\n', { mode: 0o755 });
	}
	const builds = async (SUITE: string, FAIL: string) =>
		(await step("measure", "Build the native adapters", root, { RUNNER_TEMP: root, SUITE, FAIL }, root)).ok;
	for (const FAIL of ["none", "voice-webrtc-pion", "voice-websocket-tcp", "voice-moq-native"]) {
		expect(await builds("voice", FAIL)).toBe(FAIL === "none");
	}
	// The A/V suite has none, so nothing can fail.
	expect(await builds("av", "adapters")).toBeTrue();
});

test("publish compares the uploaded run with its immediate predecessor in the same suite", async () => {
	const name = "Summarize changes since the previous run";
	const steps = jobs.upload.steps;
	const index = steps.findIndex((each) => each.name === name);
	expect(steps[index].if).toBe("inputs.action != 'deploy'");
	expect(steps[index]).toMatchObject({ env: { RUN_ID: `\${{ steps.open.outputs.run_id }}` } });
	expect(steps[index - 1].run).toBe("publish/ci/upload pull");
	expect(steps[index + 1].id).toBe("data");
	for (const [suite, pointer] of Object.entries({ av: "latest.json", voice: "voice-latest.json" })) {
		const root = join(temp, "diff", suite);
		const data = join(root, "data");
		const summary = join(root, "summary");
		const run = (run_id: string, epoch = 1) => ({ run_id, epoch, schema_version: 1, run: `runs/${run_id}/run.json` });
		const current = run("current");
		const previous = run("before");
		const compare = async (runs: ReturnType<typeof run>[]) => {
			await Bun.write(join(data, pointer), JSON.stringify({ suite, runs }));
			return step("upload", name, join(site, ".."), {
				SUITE: suite,
				RUN_ID: current.run_id,
				RUNNER_TEMP: root,
				GITHUB_STEP_SUMMARY: summary,
			});
		};
		expect((await compare([current])).ok).toBeTrue();
		expect((await compare([current, run("other", 2)])).ok).toBeTrue();
		expect(existsSync(join(data, "diff.json"))).toBeFalse();
		expect((await compare([previous])).ok).toBeFalse();
		for (const entry of [current, previous]) {
			await Bun.write(join(data, entry.run), JSON.stringify({ ...entry, suite, metrics: {}, cells: {}, adapters: {} }));
		}
		const result = await compare([run("later"), current, previous]);
		expect(result).toEqual({ ok: true, output: "" });
		expect(await Bun.file(join(data, "diff.json")).json()).toMatchObject({
			suite,
			old_run: "before",
			new_run: "current",
		});
		const md = readFileSync(join(data, "diff.md"), "utf8");
		expect(md).toContain("Component pin changes");
		expect(readFileSync(summary, "utf8")).toEndWith(md);
	}
});
