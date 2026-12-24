/**
 * The TTS service: a worker that hands over scripted speech on the shared synthesis schedule.
 *
 * It has its own event loop because a real synthesizer doesn't wait for the transport's.
 */
import { readFileSync } from "node:fs";
import { monotonic, wait } from "./clock";

const FRAME = 960;

/** What to say, and how many times faster than it plays. */
export type Script = { reply: string; speed: number };

/** One 20 ms chunk and when it was handed over. */
export type Chunk = { at: number; samples: Float32Array<ArrayBuffer> };

function pcm(path: string): Float32Array {
	const wav = readFileSync(path);
	const at = wav.indexOf("data") + 8;
	const samples = new Int16Array(wav.buffer.slice(wav.byteOffset + at, wav.byteOffset + at + wav.readUInt32LE(at - 4)));
	return Float32Array.from(samples, (sample) => sample / 32768);
}

self.onmessage = async ({ data: { reply, speed } }: MessageEvent<Script>) => {
	const speech = pcm(reply);
	let origin: number | undefined;
	for (let i = 0; i < speech.length; i += FRAME) {
		const samples = new Float32Array(FRAME);
		samples.set(speech.subarray(i, i + FRAME));
		if (origin !== undefined) {
			// Timers can fire early, and nothing exists before it is synthesized.
			const due = origin + i / 48 / speed;
			while (monotonic() < due) await wait(due - monotonic());
		}
		const at = monotonic();
		origin ??= at;
		postMessage({ at, samples } satisfies Chunk);
	}
	postMessage(null);
};
