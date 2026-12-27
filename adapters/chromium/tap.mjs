// Observe the player's mono mix without feeding anything back into the output graph.
registerProcessor('speaker', class extends AudioWorkletProcessor {
	process(inputs) {
		const samples = inputs[0][0]?.slice() ?? new Float32Array(128);
		this.port.postMessage({ time: currentTime, samples }, [samples.buffer]);
		return true;
	}
});
