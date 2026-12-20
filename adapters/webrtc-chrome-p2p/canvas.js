const canvas = new OffscreenCanvas(1280, 720);
const ctx = canvas.getContext('2d', { willReadFrequently: true });
let upload = Promise.resolve();
onmessage = ({ data: frame }) => {
	if (!frame) return upload.then(() => postMessage('done'));
	upload = upload
		.then(async () => {
			ctx.drawImage(frame, 0, 0, 1280, 720);
			frame.close();
			const body = ctx.getImageData(0, 0, 1280, 720).data;
			const response = await fetch('frame', { method: 'POST', body });
			if (!response.ok) throw Error('frame upload failed');
		})
		.catch((e) => postMessage(e.message));
};
