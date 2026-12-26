type Item = { id: string; label: string; evidence: string };
type Config = { items: Item[]; defaultA: string; defaultB: string; seed: number; mode: string };

const root = document.querySelector<HTMLElement>("[data-comparator]");
if (root) {
	const config = JSON.parse(root.querySelector("script")?.textContent ?? "{}") as Config;
	const videos = [...root.querySelectorAll<HTMLVideoElement>("video[data-side]")];
	const a = root.querySelector<HTMLSelectElement>("select[name=a]");
	const b = root.querySelector<HTMLSelectElement>("select[name=b]");
	const mode = root.querySelector<HTMLSelectElement>("select[name=mode]");
	const seed = root.querySelector<HTMLSelectElement>("select[name=seed]");
	const chart = root.querySelector<SVGSVGElement>("svg");
	const status = root.querySelector<HTMLElement>("[role=status]");
	const item = (id: string) => config.items.find((found) => found.id === id);
	const choices = () => {
		const found = config.items.filter((each) => each.id.endsWith(`/${mode?.value ?? config.mode}`));
		return found.length ? found : config.items;
	};
	const updateQuery = () => {
		const query = new URLSearchParams({
			a: a?.value ?? config.defaultA,
			b: b?.value ?? config.defaultB,
			mode: mode?.value ?? config.mode,
			seed: seed?.value ?? String(config.seed),
		});
		history.replaceState(null, "", `${location.pathname}?${query}`);
	};
	const fill = () => {
		const found = choices();
		for (const select of [a, b]) {
			if (!select) continue;
			const previous = select.value;
			select.replaceChildren(
				...[...new Map(found.map((each) => [each.id.split("/")[0], each])).values()]
					.sort((x, y) => x.label.localeCompare(y.label, "en", { sensitivity: "base" }))
					.map((each) => new Option(each.label, each.id.split("/")[0])),
			);
			if ([...select.options].some((option) => option.value === previous)) select.value = previous;
		}
	};
	const current = () => {
		const ids = choices();
		const selected = [a?.value, b?.value].map((id, i) => item(`${id}/${mode?.value ?? config.mode}`) ?? ids[i]);
		return selected.map((found) => found && { ...found, seed: Number(seed?.value ?? config.seed) });
	};
	const draw = async () => {
		if (!chart) return;
		chart.replaceChildren();
		const selected = current();
		if (selected.some((found) => !found)) return;
		const rows = await Promise.all(
			selected.map(async (found) => {
				try {
					const response = await fetch(`${found.evidence}${found.seed}/timeline.jsonl`);
					return response.ok ? response.text() : "";
				} catch {
					return "";
				}
			}),
		);
		const parsed = rows.map((text) =>
			text
				.trim()
				.split("\n")
				.filter(Boolean)
				.map((line) => JSON.parse(line) as Record<string, unknown>)
				.filter((row) => typeof row.capture_ms === "number"),
		);
		const wires = await Promise.all(
			selected.map(async (found) => {
				try {
					const response = await fetch(`${found.evidence}${found.seed}/wire_series.jsonl`);
					return response.ok
						? (await response.text())
								.trim()
								.split("\n")
								.filter(Boolean)
								.map((line) => JSON.parse(line) as Record<string, any>)
						: [];
				} catch {
					return [];
				}
			}),
		);
		const duration = Math.max(1, ...parsed.flatMap((each) => each.map((row) => Number(row.capture_ms) / 1000)));
		chart.setAttribute("viewBox", `0 0 1000 180`);
		for (const [side, values] of parsed.entries()) {
			const fresh = values.filter((row) => row.fresh !== false);
			const path = fresh
				.map(
					(row, i) =>
						`${i ? "L" : "M"}${(Number(row.capture_ms) / 1000 / duration) * 980 + 10} ${25 + side * 65 - Math.min(20, Number(row.latency_ms ?? 0) / 20)}`,
				)
				.join(" ");
			const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
			line.setAttribute("d", path);
			line.setAttribute("class", `series side-${side}`);
			chart.append(line);
			const lip = document.createElementNS("http://www.w3.org/2000/svg", "path");
			lip.setAttribute(
				"d",
				fresh
					.map(
						(row, i) =>
							`${i ? "L" : "M"}${(Number(row.capture_ms) / 1000 / duration) * 980 + 10} ${45 + side * 65 - Math.min(15, Math.abs(Number(row.lip_sync_ms ?? 0)) / 10)}`,
					)
					.join(" "),
			);
			lip.setAttribute("class", `lip side-${side}`);
			chart.append(lip);
			for (const [i, row] of values.entries()) {
				if (i === 0 || row.width == null || row.height == null) continue;
				const band = document.createElementNS("http://www.w3.org/2000/svg", "rect");
				band.setAttribute("x", String((Number(row.capture_ms) / 1000 / duration) * 980 + 10));
				band.setAttribute("y", String(58 + side * 65));
				band.setAttribute("width", "3");
				band.setAttribute("height", String(Number(row.height) >= 720 ? 5 : Number(row.height) >= 360 ? 3 : 1));
				band.setAttribute("class", `resolution side-${side}`);
				chart.append(band);
			}
			for (const row of values) {
				if (row.fresh !== false) continue;
				const freeze = document.createElementNS("http://www.w3.org/2000/svg", "rect");
				freeze.setAttribute("x", String((Number(row.capture_ms) / 1000 / duration) * 980 + 10));
				freeze.setAttribute("y", String(50 + side * 70));
				freeze.setAttribute("width", "3");
				freeze.setAttribute("height", "12");
				freeze.setAttribute("class", "freeze");
				chart.append(freeze);
			}
			for (const row of wires[side]) {
				const sample = row.up ?? row.down;
				if (!sample) continue;
				const wireLine = document.createElementNS("http://www.w3.org/2000/svg", "circle");
				wireLine.setAttribute("cx", String((Number(row.time_ms) / 1000 / duration) * 980 + 10));
				wireLine.setAttribute("cy", String(68 + side * 65 - Math.min(12, Number(sample.bytes ?? 0) / 1000000)));
				wireLine.setAttribute("r", "1.5");
				wireLine.setAttribute("class", `wire side-${side}`);
				chart.append(wireLine);
				if (sample.drops) {
					const drop = document.createElementNS("http://www.w3.org/2000/svg", "path");
					drop.setAttribute("d", `M${(Number(row.time_ms) / 1000 / duration) * 980 + 10} ${70 + side * 65}v8`);
					drop.setAttribute("class", "drop");
					chart.append(drop);
				}
			}
		}
		for (const y of [20, 90, 160]) {
			const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
			line.setAttribute("d", `M10 ${y}H990`);
			line.setAttribute("class", "axis");
			chart.append(line);
		}
	};
	const load = () => {
		const selected = current();
		for (const [i, video] of videos.entries()) {
			const found = selected[i];
			if (!found) continue;
			video.src = `${found.evidence}${found.seed}/comparison.mp4`;
			video.load();
		}
		updateQuery();
		void draw();
	};
	const sync = (source: HTMLVideoElement) =>
		videos.forEach((video) => {
			if (video !== source && Math.abs(video.currentTime - source.currentTime) > 0.08)
				video.currentTime = source.currentTime;
		});
	for (const video of videos) {
		video.addEventListener("play", () =>
			videos.forEach((each) => {
				if (each !== video) void each.play();
			}),
		);
		video.addEventListener("pause", () =>
			videos.forEach((each) => {
				if (each !== video) each.pause();
			}),
		);
		video.addEventListener("timeupdate", () => sync(video));
		video.addEventListener("ratechange", () =>
			videos.forEach((each) => {
				each.playbackRate = video.playbackRate;
			}),
		);
	}
	for (const control of [a, b, mode, seed])
		control?.addEventListener("change", () => {
			fill();
			load();
		});
	fill();
	const query = new URLSearchParams(location.search);
	if (mode && ["sender", "receiver"].includes(query.get("mode") ?? "")) mode.value = query.get("mode") as string;
	fill();
	if (a && query.get("a") && [...a.options].some((option) => option.value === query.get("a")))
		a.value = query.get("a") as string;
	if (b && query.get("b") && [...b.options].some((option) => option.value === query.get("b")))
		b.value = query.get("b") as string;
	if (seed && query.get("seed") && [...seed.options].some((option) => option.value === query.get("seed")))
		seed.value = query.get("seed") as string;
	load();
	if (status) status.textContent = "Two stacks share playback controls and a synchronized timeline.";
}
