import type { APIRoute } from "astro";
import { VOICE_DOCS } from "@/lib/voice/files";
import { runs } from "./data";
import { DOCS, markdown } from "./files";

/** Serve llms.txt, with a part for each suite that has a run. */
export const GET: APIRoute = ({ site }) => {
	const [[av], [voice]] = [runs(), runs("voice")];
	const formatNotes = (list: { adapters?: string[]; about: string }[] = []) =>
		list.length
			? `\n### What is not equal\n\n${list.map((note) => `- ${note.adapters ? `${note.adapters.map((name) => `\`${name}\``).join(", ")}: ` : ""}${note.about}`).join("\n")}\n`
			: "";
	const reports = (alias: string, charts: Map<string, string>) =>
		[
			`- [Clean metrics, pins and chart URLs](${new URL(`${alias}/summary.json`, site)})`,
			`- [Tables and recordings](${new URL(`${alias}/results.md`, site)})`,
			...[...charts].map(([label, name]) => `- [${label}](${new URL(`${alias}/charts/${name}.svg`, site)})`),
		].join("\n");
	// The publisher orders tests by increasing duration and plots the longest dropout at each placement.
	const reply = new Map<string, string>();
	for (const name of voice?.groups.reply?.scenarios ?? []) {
		const place = voice.scenarios[name].placement;
		const label = place === "start" ? "Reply start and TTFA" : place === "mid" ? "Mid-reply added delay" : "Reply TTFA";
		reply.set(`${label} vs. speech coverage (SVG)`, name);
	}
	const suites = [
		av &&
			`## Video calls\n\nStart at ${new URL("latest.json", site)}.\n\n${reports("latest", new Map([["Example SVG", "clean-sender-bitrate-vmaf"]]))}\n\n${markdown(DOCS, av, av.suites)}${formatNotes(av.notes)}`,
		voice &&
			`## Voice AI\n\nStart at ${new URL("voice-latest.json", site)}.\n\n${reports("voice-latest", reply)}\n\n${markdown(VOICE_DOCS, voice, voice.groups)}${formatNotes(voice.notes)}`,
	].filter(Boolean);
	return new Response(`# bench.moq.dev

> How live media stacks perform on the same impaired networks, measured end to end.

${suites.join("\n")}
## Code

- [moq-dev/bench](https://github.com/moq-dev/bench): runner, adapters, grader, profiles and this site
`);
};
