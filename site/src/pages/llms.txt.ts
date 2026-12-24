import type { APIRoute } from "astro";
import { latest } from "@/lib/data";
import { ENDPOINTS, EVIDENCE, FIELDS, RULES } from "@/lib/files";

const list = (entries: [string, string][]) => entries.map(([name, about]) => `- \`${name}\`: ${about}`).join("\n");

export const GET: APIRoute = ({ site }) => {
	const run = latest();
	const text = `# bench.moq.dev

> How ${Object.keys(run.adapters).length} live video stacks perform on the same impaired networks, measured end to end. Start at ${new URL("latest.json", site)}.
${run.kind === "published" ? "" : `\nThis copy holds ${run.kind} data. Do not quote its numbers.\n`}
## Rules for using the numbers

${RULES.map((rule) => `- ${rule}`).join("\n")}

## Endpoints

${list(ENDPOINTS.map(({ path, about }) => [path, about]))}

## Inside run.json

${list(Object.entries(FIELDS))}

## Evidence for each seed

${list(Object.entries(EVIDENCE))}

## Suites

${Object.entries(run.suites)
	.map(([id, suite]) => `- \`${id}\` (${suite.label}): ${suite.scenarios.map((name) => `\`${name}\``).join(", ")}`)
	.join("\n")}

## Stacks

${list(Object.entries(run.adapters).map(([id, adapter]) => [id, `${adapter.label}. ${adapter.stack}.`]))}

## Code

- [moq-dev/bench](https://github.com/moq-dev/bench): runner, adapters, grader, profiles and this site
`;
	return new Response(text);
};
