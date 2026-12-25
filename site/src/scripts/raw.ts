// Fetches a raw JSON file the first time its fold opens.

import { get, why } from "./load";

for (const fold of document.querySelectorAll<HTMLDetailsElement>("details[data-src]")) {
	fold.addEventListener("toggle", async () => {
		const out = fold.querySelector("pre");
		if (!fold.open || !out || out.dataset.done) return;
		out.textContent = "Loading";
		try {
			const response = await get(fold.dataset.src ?? "");
			out.textContent = JSON.stringify(await response.json(), null, 2);
			out.dataset.done = "1";
		} catch (error) {
			out.textContent = `This file did not load (${why(error)}). Close and open to retry.`;
		}
	});
}
