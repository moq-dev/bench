// Keep frame copies and HTTP uploads off the presentation thread.
let pending = Promise.resolve();
self.onmessage = ({ data: frame }) => {
	pending = pending
		.then(async () => {
			if (!frame) return self.postMessage("done");
			if (frame.format !== "I420") throw Error("unexpected pixel format");
			const { width, height } = frame.visibleRect;
			const bytes = new Uint8Array(frame.allocationSize());
			await frame.copyTo(bytes);
			frame.close();
			if (
				!(
					await fetch("/frame", {
						method: "POST",
						body: bytes,
						headers: { "X-Width": width, "X-Height": height },
					})
				).ok
			)
				throw Error("capture failed");
		})
		.catch((e) => self.postMessage(e.message));
};
