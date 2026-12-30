import { defineConfig } from "astro/config";

// https://astro.build/config
export default defineConfig({
	site: "https://bench.moq.dev",
	output: "static",
	trailingSlash: "always",
	devToolbar: { enabled: false },
	cacheDir: process.env.BENCH_ASTRO_CACHE_DIR ?? "./.astro/cache",
	vite: { cacheDir: process.env.BENCH_ASTRO_VITE_CACHE_DIR ?? "./.astro/vite" },
});
