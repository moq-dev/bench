/* biome-ignore-all lint/style/useTemplate: Preserve the existing chart script's string assembly. */
import { type Comparison, intervals, select } from "@/lib/compare";
import { finish, holds, isolated, parse, sizes } from "@/lib/timeline";
import { get, why } from "./load";
import { drawing, ms, node, size } from "./svg";

type Selection = NonNullable<ReturnType<typeof select>>;

async function evidence({ pair, mode }: Selection, { warmup, duration }: Comparison) {
	return Promise.all(
		pair.map(async ({ label, folder }) => {
			const wire = async () => {
				const response = await fetch(folder + "wire_series.jsonl");
				if (response.status === 404) return [];
				if (!response.ok) throw new Error("HTTP " + response.status);
				return intervals(await response.text(), mode, warmup);
			};
			let warning = "";
			const [frames, link] = await Promise.all([
				get(folder + "timeline.jsonl")
					.then((response) => response.text())
					.then((text) => parse(text, warmup)),
				wire().catch((error) => {
					warning = why(error);
					return [];
				}),
			]);
			const end = finish(frames, duration);
			const rows = frames.filter((row) => row.at <= end);
			return { label, rows, end, link, warning, still: holds(rows, -warmup, end), bands: sizes(rows, end) };
		}),
	);
}

type Tracks = Awaited<ReturnType<typeof evidence>>;

export function draw(tracks: Tracks, width: number, start: number) {
	const svg = drawing();
	const end = Math.max(...tracks.map((track) => track.end));
	const x = (t: number) => 120 + ((width - 140) * (t - start)) / (end - start);
	const hasLink = tracks.some((track) => track.link.length);
	const bottom = hasLink ? 400 : 290;
	size(svg, width, bottom + 30);
	const label = (y: number, text: string) => node(svg, "text", { x: 4, y }, text);
	for (const t of [start, 0, end]) {
		node(svg, "path", { class: "grid", d: `M${x(t)} 0V${bottom}` });
		node(
			svg,
			"text",
			{ x: x(t), y: bottom + 18, "text-anchor": t === end ? "end" : t === start ? "start" : "middle" },
			`${+t.toFixed(2)} s`,
		);
	}
	// One scale per metric, shared across the two stacks. Preserve signed sync and gaps.
	function lines(top: number, title: string, series: { at: number; value: number | null; to?: number }[][]) {
		const values = series.flat().flatMap(({ value }) => (value === null ? [] : [value]));
		const lo = Math.min(0, ...values),
			hi = Math.max(0, ...values);
		const y = (value: number) => top + 60 - (55 * (value - lo)) / (hi - lo || 1);
		label(top + 18, title);
		label(top + 39, values.length ? `${+lo.toFixed(2)} to ${+hi.toFixed(2)}` : "No samples");
		node(svg, "path", { class: "axis", d: `M120 ${y(0)}H${x(end)}` });
		for (const [trackIndex, points] of series.entries()) {
			let d = "";
			let previous: number | undefined;
			for (const [pointIndex, { at, value, to }] of points.entries()) {
				if (at < start || at > end || value === null) {
					previous = undefined;
					continue;
				}
				// Match the cell chart's fresh-frame gap rule. Wire rates cover complete intervals.
				const next = points[pointIndex + 1];
				const point = isolated(previous, at, next?.value === null ? undefined : next?.at);
				const move = to != null || previous === undefined || at - previous >= 0.25;
				d += `${move ? "M" : "L"}${x(at)} ${y(value)}`;
				if (point)
					node(svg, "circle", {
						class: `dot series-${trackIndex}`,
						fill: "currentColor",
						cx: x(at),
						cy: y(value),
						r: 2.5,
					});
				previous = at;
				if (to != null) d += `H${x(Math.min(to, end))}`;
			}
			node(svg, "path", {
				class: `series series-${trackIndex}`,
				d,
				fill: "none",
				stroke: "currentColor",
				"stroke-width": 1.6,
				"stroke-dasharray": trackIndex ? "6 4" : "none",
			});
		}
	}
	const metric = (key: "sync" | "video") =>
		tracks.map(({ rows }) => rows.filter((row) => row.fresh).map((row) => ({ at: row.at, value: row[key] })));
	lines(0, "Video delay (ms)", metric("video"));
	lines(76, "Lip sync (ms)", metric("sync"));
	if (hasLink)
		lines(
			285,
			"Link (Mbps)",
			tracks.map(({ link }) => link.map(({ from, to, bps }) => ({ at: from, to, value: bps / 1e6 }))),
		);
	const maxHeight = Math.max(1, ...tracks.flatMap((track) => track.bands.map((band) => band.height)));
	for (const [i, { still, bands, link, end: stop }] of tracks.entries()) {
		const side = i ? "B" : "A";
		const lane = (y: number, title: string) => {
			label(y + 12, title + " " + side);
			node(svg, "path", { class: "axis", d: `M120 ${y + 16}H${x(stop)}` });
		};
		const freeze = 150 + i * 26,
			resolution = 216 + i * 28;
		lane(freeze, "Frozen");
		lane(resolution, "Resolution");
		for (const { from, to } of still)
			node(svg, "rect", { x: x(from), y: freeze, width: x(to) - x(from), height: 14, fill: "currentColor" });
		for (const { from, to, height, size } of bands) {
			const h = (16 * height) / maxHeight;
			const band = node(svg, "rect", {
				x: x(from),
				y: resolution + 16 - h,
				width: x(to) - x(from),
				height: h,
				fill: "var(--soft)",
			});
			node(band, "title", {}, size);
		}
		if (link.length) {
			const y = 355 + i * 22;
			lane(y, "Drops");
			for (const { from, to, drops } of link)
				if (drops && to <= end && from >= start) {
					const mark = node(svg, "path", { d: `M${x(to)} ${y}v16`, stroke: "currentColor" });
					node(mark, "title", {}, String(drops));
				}
		}
	}
	const cross = node(svg, "path", { d: `M0 0V${bottom}`, stroke: "currentColor", "stroke-width": 2 });
	return {
		svg,
		point: (time: number) => cross.setAttribute("transform", `translate(${x(time)} 0)`),
		time: (px: number) => start + ((px - 120) * (end - start)) / (width - 140),
	};
}

function describe(track: Tracks[number], time: number) {
	const { label, rows, still, link, end } = track;
	const frame = rows.findLast((row) => row.at <= time);
	const frozen = still.some((span) => span.from <= time && span.to > time);
	const wire = link.find((span) => span.from <= time && span.to > time);
	const video =
		time > end
			? "Scoring ended"
			: [
					frozen ? "Frozen" : "",
					frame?.size,
					"Delay " + ms(frame?.video ?? null),
					"Lip sync " + ms(frame?.sync ?? null),
				]
					.filter(Boolean)
					.join(" · ");
	return [label, video, wire && `${(wire.bps / 1e6).toFixed(2)} Mbps · ${wire.drops} drops`]
		.filter(Boolean)
		.join(" · ");
}

const roots = typeof document === "undefined" ? [] : document.querySelectorAll<HTMLElement>("[data-comparator]");
for (const root of roots) {
	function find<T extends HTMLElement>(selector: string) {
		const el = root.querySelector<T>(selector);
		if (!el) throw new Error("Missing " + selector);
		return el;
	}
	const config: Comparison = JSON.parse(find("script").textContent ?? "");
	const [a, b, mode, seed, speed, sound] = ["a", "b", "mode", "seed", "speed", "sound"].map((key) =>
		find<HTMLSelectElement>(`select[name=${key}]`),
	);
	const clips = [...root.querySelectorAll("video")];
	const [clock, other] = clips;
	const play = find<HTMLButtonElement>("[data-play]"),
		seek = find<HTMLInputElement>("[data-seek]");
	const status = find("[role=status]"),
		alert = find("[role=alert]"),
		plot = find(".plot"),
		readings = find(".readings"),
		output = find("output");
	let tracks: Tracks | undefined, graph: ReturnType<typeof draw> | undefined;
	let revision = 0,
		playing = false;
	function point() {
		const time = clock.currentTime - config.warmup;
		output.textContent = time.toFixed(2) + " s";
		seek.value = String(clock.currentTime);
		graph?.point(time);
		if (tracks)
			readings.replaceChildren(
				...tracks.map((track) => {
					const p = document.createElement("p");
					p.textContent = describe(track, time);
					return p;
				}),
			);
	}
	function render() {
		if (!tracks) return;
		graph = draw(tracks, Math.max(540, plot.clientWidth), -config.warmup);
		plot.replaceChildren(graph.svg);
		point();
	}
	new ResizeObserver(render).observe(plot);
	function jump(value: number) {
		if (seek.disabled) return;
		align(Math.max(0, Math.min(value, Number(seek.max))));
		point();
	}
	plot.onclick = (event) => {
		if (graph) jump(graph.time(event.clientX - graph.svg.getBoundingClientRect().left) + config.warmup);
	};
	seek.oninput = () => jump(seek.valueAsNumber);
	speed.onchange = () => {
		for (const clip of clips) clip.playbackRate = Number(speed.value);
	};
	sound.onchange = () => {
		for (const [i, clip] of clips.entries()) clip.muted = sound.selectedIndex !== i + 1;
	};
	// Pause both clocks through seeks and buffering. Invalidate outstanding play promises
	// whenever the selection or playback intent changes.
	let pending = 0;
	let aligning = false;
	function stop() {
		pending++;
		for (const clip of clips) {
			clip.pause();
			clip.playbackRate = Number(speed.value);
		}
	}
	function pause() {
		playing = aligning = false;
		play.textContent = "Play both";
		stop();
	}
	async function start() {
		const attempt = ++pending;
		try {
			await Promise.all(clips.map((clip) => clip.play()));
		} catch (error) {
			if (attempt !== pending) return;
			pause();
			alert.textContent = `Playback failed (${why(error)}).`;
		}
	}
	function resume() {
		if (
			!aligning ||
			clips.some((clip) => clip.seeking || (clip.readyState < HTMLMediaElement.HAVE_FUTURE_DATA && !clip.ended))
		)
			return;
		aligning = false;
		if (playing) void start();
	}
	function align(time: number) {
		stop();
		aligning = true;
		for (const clip of clips) {
			clip.preload = "auto";
			if (clip.currentTime !== time) clip.currentTime = time;
		}
		resume();
	}
	play.onclick = () => {
		if (playing) return pause();
		alert.textContent = "";
		playing = true;
		play.textContent = "Pause both";
		if (clips.some((clip) => clip.ended)) align(0);
		else if (aligning) resume();
		else void start();
	};
	clock.ontimeupdate = () => {
		if (playing && !aligning && !clips.some((clip) => clip.seeking || clip.ended)) {
			const drift = other.currentTime - clock.currentTime;
			// A chart gap needs a shared seek. Correct smaller drift over one second,
			// by at most one source frame per second of playback.
			const frame = 1 / 30;
			if (Math.abs(drift) >= 0.25) align(clock.currentTime);
			else other.playbackRate = Number(speed.value) * (1 - Math.max(-frame, Math.min(frame, drift)));
		}
		point();
	};
	for (const clip of clips) {
		clip.onseeked = clip.oncanplay = resume;
		clip.onwaiting = () => {
			if (playing && !aligning && clip.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) align(clip.currentTime);
		};
		clip.onloadedmetadata = () => {
			if (!clips.every((c) => Number.isFinite(c.duration))) return;
			seek.max = String(Math.min(...clips.map((c) => c.duration)));
			play.disabled = seek.disabled = false;
		};
		clip.onended = pause;
		clip.onpause = () => {
			if (playing && !aligning && clip.paused) pause();
		};
		clip.onerror = () => {
			pause();
			play.disabled = seek.disabled = true;
			alert.textContent = "A comparison clip could not load. Check the individual cell evidence.";
		};
	}
	async function load(query: URLSearchParams) {
		const selected = select(config, query);
		if (!selected) {
			// A cell can link here even when it is the only stack measured in its mode.
			const notice = document.createElement("p");
			notice.textContent = `This run has no pair of measured stacks in ${query.get("mode")} mode.`;
			const alternate = document.createElement("a");
			const available = config.modes[0].mode;
			query.set("mode", available);
			alternate.href = "?" + query;
			alternate.textContent = `Compare in ${available} mode`;
			root.replaceChildren(notice, alternate);
			return;
		}
		const version = ++revision;
		pause();
		play.disabled = seek.disabled = true;
		seek.value = "0";
		output.textContent = -config.warmup + " s";
		alert.textContent = "";
		status.textContent = "Loading timelines…";
		plot.replaceChildren();
		readings.replaceChildren();
		tracks = graph = undefined;
		mode.value = selected.mode;
		seed.value = String(selected.seed);
		for (const [i, stack] of selected.pair.entries()) {
			const picker = [a, b][i];
			picker.replaceChildren(...selected.stacks.map(({ label, id }) => new Option(label, id, false, id === stack.id)));
			root.querySelectorAll<HTMLAnchorElement>(".side a")[i].href = stack.href;
			const clip = clips[i];
			clip.setAttribute("aria-label", stack.label);
			clip.defaultPlaybackRate = Number(speed.value);
			clip.src = stack.folder + "comparison.mp4";
			clip.load();
		}
		history.replaceState(
			null,
			"",
			"?" + new URLSearchParams({ a: a.value, b: b.value, mode: mode.value, seed: seed.value }),
		);
		try {
			const data = await evidence(selected, config);
			if (version !== revision) return;
			tracks = data;
			status.textContent = data
				.filter((t) => !t.link.length)
				.map((t) => `${t.label} · Link samples unavailable${t.warning ? " (" + t.warning + ")" : ""}.`)
				.join(" ");
			render();
		} catch (error) {
			if (version === revision) status.textContent = "Timeline unavailable (" + why(error) + ").";
		}
	}
	for (const picker of [a, b, seed, mode])
		picker.onchange = () => {
			const query = new URLSearchParams({ a: a.value, b: b.value, mode: mode.value, seed: seed.value });
			if (a.value === b.value) query.delete(picker === b ? "a" : "b");
			void load(query);
		};
	void load(new URLSearchParams(location.search));
}
