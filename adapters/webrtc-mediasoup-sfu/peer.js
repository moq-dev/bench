import { Device, version } from "mediasoup-client";

const device = new Device();
let transport, input, output, ready, openStream, capture;
window.setup = async ({ mode, routerRtpCapabilities }) => {
  await device.load({ routerRtpCapabilities });
  const media = await import(new URL("media.mjs", location.href));
  capture = media.capture;
  if (mode === "sender") input = await media.source();
  return device.recvRtpCapabilities;
};
function wire() {
  ready = Promise.withResolvers();
  transport.on("connect", ({ dtlsParameters }, ok, fail) => connect(dtlsParameters).then(ok, fail));
  transport.on("connectionstatechange", (state) => {
    if (state === "connected") ready.resolve();
    if (["disconnected", "failed"].includes(state)) ready.reject(Error(state));
  });
}
window.connected = () => ready.promise;
window.send = async (options) => {
  transport = device.createSendTransport(options);
  wire();
  transport.on("produce", ({ kind, rtpParameters }, ok, fail) =>
    publish({ kind, rtpParameters }).then(ok, fail));
  for (const track of input.stream.getTracks())
    await transport.produce({ track, streamId: "bench", codecOptions: {
      opusStereo: false, opusDtx: true, opusFec: true, opusNack: true, videoGoogleStartBitrate: 1000,
    }, ...(track.kind === "video" ? { encodings: [
      { scaleResolutionDownBy: 4, maxBitrate: 500000, scalabilityMode: "L1T3" },
      { scaleResolutionDownBy: 2, maxBitrate: 1000000, scalabilityMode: "L1T3" },
      { scaleResolutionDownBy: 1, maxBitrate: 5000000, scalabilityMode: "L1T3" },
    ] } : {}) });
};
window.play = () => input.play();
window.receive = async ({ options, subscriptions }) => {
  openStream = new MediaStream();
  transport = device.createRecvTransport(options);
  wire();
  for (const sub of subscriptions)
    openStream.addTrack((await transport.consume({ ...sub, streamId: "bench" })).track);
  output = await capture(openStream);
};
window.finish = (origin) => output.stop(origin);
window.inspect = async () => {
  const stats = await transport.getStats();
  const values = [...stats.values()];
  const streams = values.filter((s) => ["outbound-rtp", "inbound-rtp"].includes(s.type));
  const bundle = stats.get(streams[0]?.transportId);
  const pair = stats.get(bundle?.selectedCandidatePairId);
  if (!bundle || pair?.state !== "succeeded" || streams.some(s => s.transportId !== bundle.id))
    throw Error("expected one selected UDP pair for all RTP streams");
  const local = stats.get(pair.localCandidateId), remote = stats.get(pair.remoteCandidateId);
  const media = streams.filter(s => s.codecId || s.framesDecoded !== 0).map((s) => ({
    kind: s.kind, ssrc: s.ssrc, codec: stats.get(s.codecId)?.mimeType.toLowerCase(),
    clockRate: stats.get(s.codecId)?.clockRate, channels: stats.get(s.codecId)?.channels,
    fmtp: stats.get(s.codecId)?.sdpFmtpLine, backend: s.encoderImplementation ?? s.decoderImplementation,
    rid: s.rid, frames: s.framesEncoded ?? s.framesDecoded, bytes: s.bytesSent ?? s.bytesReceived,
    width: s.frameWidth, height: s.frameHeight,
  }));
  const candidate = ({ address, port, protocol, candidateType, relatedAddress, relatedPort }) => ({ address, port, protocol, candidateType, relatedAddress, relatedPort });
  return { local: candidate(local), remote: candidate(remote), media, version };
};
