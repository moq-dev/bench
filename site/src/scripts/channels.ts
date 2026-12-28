// Plays one side of a stereo clip in both ears, and lets `button[data-clip]` play without a player of its own.
// A button plays what arrived, unless it has `data-picked` to follow the picker.

const ROUTES: Record<string, [left: number, right: number]> = { said: [0, 0], heard: [1, 1], both: [0, 1] };
const picks = [...document.querySelectorAll<HTMLInputElement>("input[name=side]")];
const routed = new Map<HTMLAudioElement, () => void>();
let context: AudioContext | undefined;

/** Send the chosen side of a clip to the speakers. Browsers allow this only after a click. */
function route(audio: HTMLAudioElement) {
	context ??= new AudioContext();
	context.resume();
	let connect = routed.get(audio);
	if (!connect) {
		const source = context.createMediaElementSource(audio);
		const [splitter, merger] = [context.createChannelSplitter(2), context.createChannelMerger(2)];
		source.connect(splitter);
		merger.connect(context.destination);
		connect = () => {
			const follows = audio !== shared || playing?.dataset.picked !== undefined;
			const ears = ROUTES[(follows && picks.find((pick) => pick.checked)?.value) || "heard"];
			splitter.disconnect();
			ears.forEach((side, ear) => {
				splitter.connect(merger, side, ear);
			});
		};
		routed.set(audio, connect);
	}
	connect();
}

for (const pick of picks)
	pick.addEventListener("change", () => {
		for (const connect of routed.values()) connect();
	});
const players = document.querySelectorAll("audio");
for (const audio of players)
	audio.addEventListener("play", () => {
		for (const other of players) if (other !== audio) other.pause();
		route(audio);
	});

const shared = new Audio();
let playing: HTMLButtonElement | undefined;
const halt = () => {
	shared.pause();
	playing?.setAttribute("aria-pressed", "false");
	playing = undefined;
};
shared.addEventListener("ended", halt);
for (const button of document.querySelectorAll<HTMLButtonElement>("button[data-clip]")) {
	const { title } = button;
	button.addEventListener("click", async () => {
		const again = playing === button;
		halt();
		if (again) return;
		shared.src = button.dataset.clip ?? "";
		playing = button;
		button.setAttribute("aria-pressed", "true");
		button.classList.remove("failed");
		button.title = title;
		route(shared);
		try {
			await shared.play();
		} catch (error) {
			// Another click may have replaced this clip while it loaded.
			if (playing !== button) return;
			halt();
			button.classList.add("failed");
			button.title = `Did not play: ${error}`;
		}
	});
}
// Another test or seed may have hidden the only button that stops the clip.
document.addEventListener("change", () => {
	if (playing?.offsetParent === null) halt();
});
