import { defineConfig } from "astro/config";

// https://astro.build/config
export default defineConfig({
	site: "https://bench.moq.dev",
	output: "static",
	trailingSlash: "always",
	devToolbar: { enabled: false },
	cacheDir: "./.astro/cache",
	vite: { cacheDir: "./.astro/vite" },
});
