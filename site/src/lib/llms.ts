import type { APIRoute } from "astro";
import { VOICE_DOCS } from "@/voice/lib/files";
import { runs } from "./data";
import { DOCS, markdown } from "./files";

/** Serve llms.txt, with a part for each suite that has a run. */
export const GET: APIRoute = ({ site }) => {
	const [[av], [voice]] = [runs(), runs("voice")];
	const suites = [
		av && `## Video calls\n\nStart at ${new URL("latest.json", site)}.\n\n${markdown(DOCS, av, av.suites)}`,
		voice &&
			`## Voice AI\n\nStart at ${new URL("voice-latest.json", site)}.\n\n${markdown(VOICE_DOCS, voice, voice.groups)}
### What is not equal

${voice.notes.map((note) => `- ${note.adapters ? `${note.adapters.map((name) => `\`${name}\``).join(", ")}: ` : ""}${note.about}`).join("\n")}
`,
	].filter(Boolean);
	return new Response(`# bench.moq.dev

> How live media stacks perform on the same impaired networks, measured end to end.

${suites.join("\n")}
## Code

- [moq-dev/bench](https://github.com/moq-dev/bench): runner, adapters, grader, profiles and this site
`);
};
