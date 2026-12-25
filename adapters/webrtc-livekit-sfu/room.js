// Epoch 1's deepest queue holds 2 s, but a rate step can stretch it. Presentations
// on cellular-deep have run 5.2 s late.
const TAIL_MS = 6000

async function benchmark({ mode, sending, url, token, minLatencyMs, maxLatencyMs }) {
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
  const media = await import(location.href + 'media.mjs')
  const offset = await media.monotonic()
  const connect = () => room.connect(url, token, { autoSubscribe: !sending, rtcConfig: { iceServers: [] } })
  const { registered, timestamps, presentation, ended } = await (sending
    ? send(media, room, connect, offset, connections)
    : receive(media, room, connect, offset, minLatencyMs, connections))

  if (connections.length !== 1) throw Error('expected one peer connection, got ' + connections.length)
  // Chromium names codec implementations only during active device capture.
  // Open an unpublished fake microphone after playout to read them.
  const device = await navigator.mediaDevices.getUserMedia({ audio: true })
  const budget = minLatencyMs !== null || maxLatencyMs !== null ? { minLatencyMs, maxLatencyMs } : null
  const observed = observe(mode, sending, connections[0], await connections[0].getStats(), ended, budget)
  device.getTracks().forEach(track => track.stop())
  if (registered) observed.simulcast = { ...observed.simulcast, ...registered }
  if (presentation) observed.receiver = { presentation }
  if (sending) await announce('observed', {})
  else await wait('observed')
  closing = true
  await room.disconnect()
  return { manifest: observed, timestamps }
}

async function send({ source }, room, connect, offset, connections) {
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
  await wait('joined')
  const { origin, finished } = await input.play()
  await announce('origin', { origin_ms: origin + offset })
  await finished
  const ended = await connections[0].getStats()
  await announce('ended', {})
  await wait('drained')
  return { registered: await askServer(), ended }
}

async function receive({ capture }, room, connect, offset, minLatencyMs, connections) {
  const output = await capture()
  room.on(LivekitClient.RoomEvent.TrackSubscribed, track => {
    if (minLatencyMs !== null) {
      for (const pc of connections) {
        for (const receiver of pc.getReceivers()) receiver.jitterBufferTarget = minLatencyMs
      }
    }
    output.attach(track.mediaStreamTrack)
  })
  await connect()
  await announce('joined', {})
  const { origin_ms } = await wait('origin')
  await wait('ended')
  await new Promise(resolve => setTimeout(resolve, TAIL_MS + (minLatencyMs ?? 0)))
  const captured = await output.stop(origin_ms, offset)
  const registered = await askServer()
  await announce('drained', {})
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
