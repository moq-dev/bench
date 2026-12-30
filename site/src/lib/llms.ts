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
	const reports = (alias: string, chart?: string) =>
		`- [Clean metrics, pins and chart URLs](${new URL(`${alias}/summary.json`, site)})\n- [Tables and recordings](${new URL(`${alias}/results.md`, site)})\n${chart ? `- [Example SVG](${new URL(`${alias}/charts/${chart}.svg`, site)})\n` : ""}`;
	const suites = [
		av &&
			`## Video calls\n\nStart at ${new URL("latest.json", site)}.\n\n${reports("latest", "clean-sender-bitrate-vmaf")}\n${markdown(DOCS, av, av.suites)}${formatNotes(av.notes)}`,
		// The last reply test drops out for longest, and latest in the reply. How long depends on the epoch.
		voice &&
			`## Voice AI\n\nStart at ${new URL("voice-latest.json", site)}.\n\n${reports("voice-latest", voice.groups.reply?.scenarios.at(-1))}\n${markdown(VOICE_DOCS, voice, voice.groups)}${formatNotes(voice.notes)}`,
	].filter(Boolean);
	return new Response(`# bench.moq.dev

> How live media stacks perform on the same impaired networks, measured end to end.

${suites.join("\n")}
## Code

- [moq-dev/bench](https://github.com/moq-dev/bench): runner, adapters, grader, profiles and this site
`);
};
