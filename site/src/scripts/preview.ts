// Plays the call that a row draws, right under it, and marks the moment on its line. One player serves the page, so
// only one call plays at a time, and none shows a picture before that.

const player = document.querySelector<HTMLElement>("[data-player]");
const video = player?.querySelector("video");
const mark = document.createElement("i");
mark.className = "now";
let playing: HTMLButtonElement | undefined;

/** Follow the video for as long as it plays. The line starts after the warmup. */
function follow() {
	if (!playing || !video) return;
	const { from, span } = playing.dataset;
	const share = (video.currentTime - Number(from)) / Number(span);
	mark.style.left = `${100 * Math.min(1, Math.max(0, share))}%`;
	requestAnimationFrame(follow);
}

function halt() {
	video?.pause();
	playing?.setAttribute("aria-pressed", "false");
	playing = undefined;
	mark.remove();
	if (player) player.hidden = true;
}

if (player && video) {
	video.addEventListener("ended", halt);
	video.addEventListener("click", () => (video.paused ? video.play() : video.pause()));
	for (const button of document.querySelectorAll<HTMLButtonElement>("button[data-video]")) {
		const { title } = button;
		button.addEventListener("click", async () => {
			const again = playing === button;
			halt();
			if (again) return;
			playing = button;
			button.setAttribute("aria-pressed", "true");
			button.classList.remove("failed");
			button.title = title;
			const row = button.closest(".row");
			row?.querySelector(".line")?.append(mark);
			row?.after(player);
			player.hidden = false;
			video.setAttribute("aria-label", button.dataset.about ?? "");
			video.src = `${button.dataset.video}#t=${button.dataset.from}`;
			follow();
			try {
				await video.play();
			} catch (error) {
				// Another click may have replaced this video while it loaded.
				if (playing !== button) return;
				halt();
				button.classList.add("failed");
				button.title = `Did not play: ${error}`;
			}
		});
	}
	// Another network may have hidden the only button that stops the video.
	document.addEventListener("change", () => {
		if (playing?.offsetParent === null) halt();
	});
}

// A file of its own, so its names are too.
export {};
