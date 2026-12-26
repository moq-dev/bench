import { capture, monotonic, source } from './media.mjs'
import { codecNames, encodedBytes, latencyBudget, media, reportedBytes } from './webrtc-stats.mjs'

// Epoch 1's deepest queue holds 2 s, but a rate step can stretch it. Presentations
// on cellular-deep have run 5.2 s late.
const TAIL_MS = 10000

globalThis.run = async ({ mode, sending, url, token, min_latency_ms, max_latency_ms }) => {
  const { Room, RoomEvent, setLogLevel } = LivekitClient
  setLogLevel('warn')
  // The SDK keeps its connection private. Hold on to it for getStats() and the SDP.
  const connections = []
  window.RTCPeerConnection = class extends RTCPeerConnection {
    constructor(config) {
      super(config)
      connections.push(this)
    }
    setLocalDescription(desc) {
      // The SDK appends stereo=1 on renegotiation even for mono publishers.
      // Keep Opus's mono default for the shared 48 kHz track processor.
      if (!sending && desc?.sdp) desc.sdp = desc.sdp.replace(/;stereo=1\b/g, '')
      return super.setLocalDescription(desc)
    }
  }
  const room = new Room({ dynacast: false })
  let closing = false
  for (const event of [RoomEvent.Reconnecting, RoomEvent.SignalReconnecting, RoomEvent.Disconnected]) {
    room.on(event, () => {
      // Unhandled on purpose: the driver aborts on any page error.
      if (!closing) Promise.reject(Error('LiveKit ' + event))
    })
  }
  const offset = await monotonic()
  const connect = () => room.connect(url, token, { autoSubscribe: !sending, rtcConfig: { iceServers: [] } })
  const { registered, timestamps, presentation, ended } = await (sending
    ? send(room, connect, offset, connections)
    : receive(room, connect, offset, min_latency_ms, connections))

  if (connections.length !== 1) throw Error('expected one peer connection, got ' + connections.length)
  const [connection] = connections
  // Chromium names codec implementations only during active device capture.
  // Hold an unpublished fake microphone after playout, until the report has been read.
  const device = await navigator.mediaDevices.getUserMedia({ audio: true })
  const stats = await connection.getStats()
  const camera = connection.getTransceivers().find(({ sender }) => sender.track?.kind === 'video')
  const { manifest, streams, raw } = media({
    stats, sending, ended, encodings: sending ? camera.sender.getParameters().encodings : undefined,
    local: connection.currentLocalDescription.sdp, remote: connection.currentRemoteDescription.sdp
  })
  manifest.versions = { ...manifest.versions, 'livekit-client': LivekitClient.version }
  device.getTracks().forEach(track => track.stop())
  // Stats name the codec inside RED, so report what the SFU answered, preferred first.
  const microphone = streams.find(({ kind }) => kind === 'audio')
  const audio = {
    sdp_codecs: codecNames(connection.currentRemoteDescription.sdp, microphone.mid),
    opus_fmtp: raw.formats.audio.sdpFmtpLine
  }
  if (sending) {
    manifest.audio = { sent: audio }
    manifest.audio_energy = { sent: [...stats.values()].find(s => s.type === 'media-source' && s.kind === 'audio')?.totalAudioEnergy }
    if (mode === 'sender') manifest.encoded_bytes = { up: encodedBytes(streams) }
  } else {
    // Chromium discards each redundant copy it did not need.
    const { packetsReceived: packets_received, packetsDiscarded: packets_discarded, totalAudioEnergy } = microphone
    manifest.audio = { received: { ...audio, packets_received, packets_discarded } }
    manifest.audio_energy = { received: totalAudioEnergy }
    if (mode === 'receiver') manifest.encoded_bytes = { down: reportedBytes(stats, streams) }
    Object.assign(manifest, latencyBudget(connection.getReceivers(), min_latency_ms, max_latency_ms))
  }
  manifest[sending ? 'sender' : 'receiver'] = { ...raw, presentation }
  if (registered) manifest.simulcast = { ...manifest.simulcast, ...registered }
  // The peer hosts the SFU, so it must outlive the other client.
  if (sending) await signal('observed')
  else await signaled('observed')
  closing = true
  await room.disconnect()
  return { manifest, timestamps }
}

async function send(room, connect, offset, connections) {
  const { VideoPresets, Track } = LivekitClient
  const input = await source()
  await connect()
  await Promise.all([
    room.localParticipant.publishTrack(input.stream.getVideoTracks()[0], {
      source: Track.Source.Camera, videoCodec: 'h264', backupCodec: false, simulcast: true,
      videoEncoding: VideoPresets.h720.encoding,
      videoSimulcastLayers: [VideoPresets.h180, VideoPresets.h360]
    }),
    room.localParticipant.publishTrack(input.stream.getAudioTracks()[0], {
      source: Track.Source.Microphone
    })
  ])
  // LiveKit announces video to subscribers only after receiving publisher RTP,
  // so wait for the receiver to join but not for its subscriptions.
  await signaled('joined')
  const { origin, finished } = await input.play()
  await signal('origin.json', { origin_ms: origin + offset })
  await finished
  const ended = await connections[0].getStats()
  await signal('ended')
  await signaled('drained')
  return { registered: await askServer(), ended }
}

async function receive(room, connect, offset, min_latency_ms, connections) {
  const output = await capture()
  room.on(LivekitClient.RoomEvent.TrackSubscribed, track => {
    if (min_latency_ms !== null) {
      for (const pc of connections) {
        for (const receiver of pc.getReceivers()) receiver.jitterBufferTarget = min_latency_ms
      }
    }
    output.attach(track.mediaStreamTrack)
  })
  await connect()
  await signal('joined')
  const { origin_ms } = await signaled('origin.json')
  await signaled('ended')
  await new Promise(resolve => setTimeout(resolve, TAIL_MS + (min_latency_ms ?? 0)))
  const captured = await output.stop(origin_ms, offset)
  const registered = await askServer()
  await signal('drained')
  return { registered, ...captured }
}

// Only the role beside the SFU can ask it for the publisher's simulcast layers.
async function askServer() {
  const tracks = await published()
  if (!tracks) return
  const video = tracks.filter(track => track.type === 'VIDEO')
  if (video.length !== 1) throw Error('expected one published video track, got ' + video.length)
  return { sfu_rids: video[0].layers.map(({ rid }) => rid) }
}
