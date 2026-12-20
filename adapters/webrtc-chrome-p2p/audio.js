registerProcessor(
	'tap',
	class extends AudioWorkletProcessor {
		process([input]) {
			if (input.length) this.port.postMessage({ time: currentTime, pcm: input[0] });
			return true;
		}
	},
);
