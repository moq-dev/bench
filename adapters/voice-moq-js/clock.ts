import { dlopen } from "bun:ffi";

// Bun counts process.hrtime from its own start, and the runner needs CLOCK_MONOTONIC.
const libc = dlopen("libc.so.6", { clock_gettime: { args: ["i32", "ptr"], returns: "i32" } });
const CLOCK_MONOTONIC = 1;
const timespec = new BigInt64Array(2);

/** The runner's clock, in milliseconds. */
export function monotonic() {
	if (libc.symbols.clock_gettime(CLOCK_MONOTONIC, timespec)) throw new Error("clock_gettime failed");
	return Number(timespec[0]) * 1000 + Number(timespec[1]) / 1e6;
}

/** Sleep for `ms`, or only yield when it has passed. */
export const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
