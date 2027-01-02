// Plays the call that a row draws, right under it, and marks the moment on its line. One player serves the page, so
// only one call plays at a time, and none shows a picture before that.

const player = document.querySelector<HTMLElement>("[data-player]");
const video = player?.querySelector("video");
const mark = document.createElement("i");
mark.className = "now";
let playing: HTMLButtonElement | undefined;
let frame = 0;

function position() {
	if (!playing || !video) return;
	const { from, span } = playing.dataset;
	const share = (video.currentTime - Number(from)) / Number(span);
	mark.style.left = `${100 * Math.min(1, Math.max(0, share))}%`;
}

/** Follow the video only while it is actively playing. The line starts after the warmup. */
function follow() {
	frame = 0;
	if (!playing || !video || video.paused || video.ended) return;
	position();
	frame = requestAnimationFrame(follow);
}

function halt() {
	if (frame) {
		cancelAnimationFrame(frame);
		frame = 0;
	}
	if (document.fullscreenElement && (document.fullscreenElement === video || document.fullscreenElement === player)) {
		void document.exitFullscreen?.().catch(() => {});
	}
	video?.pause();
	playing?.setAttribute("aria-pressed", "false");
	playing = undefined;
	mark.remove();
	if (player) player.hidden = true;
}

if (player && video) {
	video.addEventListener("ended", () => {
		if (frame) {
			cancelAnimationFrame(frame);
			frame = 0;
		}
		position();
	});
	video.addEventListener("play", () => {
		if (!frame) follow();
	});
	video.addEventListener("pause", () => {
		if (frame) {
			cancelAnimationFrame(frame);
			frame = 0;
		}
		position();
	});
	video.addEventListener("seeked", position);
	video.addEventListener("timeupdate", position);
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
			position();
			try {
				await video.play();
			} catch (error) {
				// Another click replaced this video, or the viewer paused it before playback started.
				if (playing !== button || (error instanceof DOMException && error.name === "AbortError")) return;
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
