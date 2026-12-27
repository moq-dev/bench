import { defineConfig } from "astro/config";

// https://astro.build/config
export default defineConfig({
	site: "https://bench.moq.dev",
	output: "static",
	trailingSlash: "always",
	devToolbar: { enabled: false },
});
