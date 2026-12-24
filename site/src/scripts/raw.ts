// Fetches a raw JSON file the first time its fold opens.

for (const fold of document.querySelectorAll<HTMLDetailsElement>("details[data-src]")) {
	fold.addEventListener("toggle", async () => {
		const out = fold.querySelector("pre");
		if (!fold.open || !out || out.dataset.done) return;
		out.textContent = "Loading";
		try {
			const response = await fetch(fold.dataset.src ?? "");
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			out.textContent = JSON.stringify(await response.json(), null, 2);
			out.dataset.done = "1";
		} catch (error) {
			out.textContent = `This file did not load (${error instanceof Error ? error.message : error}). Close and open to retry.`;
		}
	});
}
