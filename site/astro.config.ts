import { globSync } from "node:fs";
import type { AstroIntegration } from "astro";
import { defineConfig } from "astro/config";
import { runs } from "./src/lib/data";

const VOICE = "./src/voice/pages/voice";

/** Add the Voice pages to a site that already has the video ones. */
const voice: AstroIntegration = {
	name: "voice",
	hooks: {
		"astro:config:setup": ({ injectRoute }) => {
			for (const file of globSync("**/*.{astro,ts}", { cwd: VOICE })) {
				const pattern = `/voice/${file.replace(/(index)?\.(astro|ts)$/, "")}`;
				injectRoute({ pattern, entrypoint: `${VOICE}/${file}` });
			}
		},
	},
};
const [video, calls] = [runs().length > 0, runs("voice").length > 0];

// https://astro.build/config
export default defineConfig({
	site: "https://bench.moq.dev",
	output: "static",
	// A suite is on the site once it has a run, and alone it is the whole site. Before any run, src/empty is.
	srcDir: video ? "./src" : calls ? "./src/voice" : "./src/empty",
	integrations: video && calls ? [voice] : [],
	trailingSlash: "always",
	devToolbar: { enabled: false },
});
