import { defineConfig } from "astro/config";
import { runs } from "./src/lib/data";

// https://astro.build/config
export default defineConfig({
	site: "https://bench.moq.dev",
	output: "static",
	// Until the first run, src/empty is the whole site. Every page in src needs a run.
	srcDir: runs().length ? "./src" : "./src/empty",
	trailingSlash: "always",
	devToolbar: { enabled: false },
});
