// Details for a mark on hover or focus. Everything here is also in a table on some page.

const tip = document.createElement("div");
tip.className = "tip";
tip.hidden = true;
tip.setAttribute("aria-hidden", "true");
document.body.append(tip);

function line(tag: "strong" | "span", text: string) {
	const node = document.createElement(tag);
	node.textContent = text;
	return node;
}

function show(link: HTMLElement | SVGElement) {
	const lines = [line("span", link.dataset.tip ?? "")];
	if (link.dataset.lines !== undefined) {
		const [first, ...rest] = link.dataset.lines.split("|");
		lines.push(line("strong", first), ...rest.map((text) => line("span", text)));
		return place(link, lines);
	}
	const value = [...link.querySelectorAll<HTMLElement>(".v")].find((found) => found.offsetParent !== null);
	if (value) {
		const { label = "", seeds = "", iqr } = value.dataset;
		lines.push(line("strong", `${value.querySelector("b")?.textContent} ${label.toLowerCase()}`));
		seeds.split("|").forEach((seed, i) => {
			lines.push(line("span", `Seed ${i + 1}: ${seed}`));
		});
		if (iqr) lines.push(line("span", `Interquartile range: ${iqr}`));
		for (const also of value.querySelectorAll(".also")) lines.push(line("span", also.textContent ?? ""));
	} else {
		lines.push(line("strong", link.textContent?.trim() ?? ""), line("span", link.dataset.reason ?? ""));
	}
	place(link, lines);
}

function place(link: Element, lines: HTMLElement[]) {
	tip.replaceChildren(...lines);
	tip.hidden = false;
	const at = link.getBoundingClientRect();
	const { width, height } = tip.getBoundingClientRect();
	const above = at.top - height - 8;
	tip.style.left = `${Math.max(8, Math.min(innerWidth - width - 8, at.left + at.width / 2 - width / 2))}px`;
	tip.style.top = `${above >= 8 ? above : at.bottom + 8}px`;
}

function hide() {
	tip.hidden = true;
}

const target = (event: Event) => (event.target as Element).closest<HTMLElement | SVGElement>("[data-tip]");

document.addEventListener("pointerover", (event) => {
	const link = target(event);
	// A tap follows the link, so only a mouse gets the tooltip.
	if (link && event.pointerType === "mouse") show(link);
	else hide();
});
document.addEventListener("focusin", (event) => {
	const link = target(event);
	if (link?.matches(":focus-visible")) show(link);
	else hide();
});
document.addEventListener("focusout", hide);
document.addEventListener("scroll", hide, { capture: true, passive: true });
document.addEventListener("keydown", (event) => {
	if (event.key === "Escape") hide();
});
