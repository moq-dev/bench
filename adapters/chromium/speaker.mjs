// One Opus frame. Chromium's 10 ms device callbacks can move the reading by a tick.
const JUMP_MS = 20;

/**
 * When the speaker plays each captured sample, from `AudioContext.getOutputTimestamp()`.
 *
 * Chromium stamps a late callback with the newest device time. After its audio thread stalls, the
 * context reads late until it has worked through the callbacks it missed. The device never plays
 * faster than real time, so a reading that comes back down proves the ones above it were late.
 */
export class SpeakerClock {
	/** From which sample on the context's time zero was heard at `zero`, in page milliseconds. */
	#segments = [];
	#moved;
	/** Milliseconds of jumps withdrawn, which count a stalled audio thread and not a moved speaker. */
	withdrawn_ms = 0;
	withdrawals = [];

	/** Take the output timestamp read as `sample`, at context `time` seconds, reached the capture. */
	read({ performanceTime, contextTime }, time, sample) {
		if (!performanceTime) return;
		const zero = performanceTime - contextTime * 1000;
		const known = this.#segments.at(-1)?.zero;
		if (Math.abs(zero - known) <= JUMP_MS) this.#moved = undefined;
		// The player suspends its context while nothing plays, which stops the context's clock.
		// A context that just resumed can pair two unrelated times once, so a second stamp must agree.
		else if (!this.#moved || Math.abs(zero - this.#moved.zero) > JUMP_MS) this.#moved = { zero, performanceTime, time, sample };
		else if (performanceTime !== this.#moved.performanceTime) {
			const proof = this.#moved;
			let segment = this.running ? this.#moved : { zero: this.#moved.zero, time, sample: 0 };
			while (this.#segments.at(-1)?.zero > segment.zero) {
				const late = this.#segments.pop();
				segment = { ...late, zero: segment.zero };
			}
			const withdrawn = Math.max(0, known - segment.zero) || 0;
			this.withdrawn_ms += withdrawn;
			if (withdrawn) this.withdrawals.push({ at: segment.zero + proof.time * 1000, ms: withdrawn });
			this.#segments.push(segment);
			this.#moved = undefined;
		}
	}

	get running() {
		return this.#segments.length > 0;
	}

	/** When a context time in seconds is heard, on the page's clock. */
	heard(time) {
		return this.#segments.at(-1).zero + time * 1000;
	}

	/** Each sample whose time doesn't follow from the one before it. */
	get marks() {
		return this.#segments.map(({ sample, time, zero }) => ({ sample, at: zero + time * 1000 }));
	}
}
