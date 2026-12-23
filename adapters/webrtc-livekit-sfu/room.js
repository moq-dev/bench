// Epoch 1's deepest queue holds 2 s, but a rate step can stretch it. Presentations
// on cellular-deep have run 5.2 s late.
const TAIL_MS = 6000

async function benchmark({ mode, sending, url, token, offset }) {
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
  const connect = () => room.connect(url, token, { autoSubscribe: !sending, rtcConfig: { iceServers: [] } })
  const { manifest, times } = await (sending ? send(room, connect, offset) : receive(room, connect, offset))

  if (connections.length !== 1) throw Error('expected one peer connection, got ' + connections.length)
  // Chromium names codec implementations only during active device capture.
  // Open an unpublished fake microphone after playout to read them.
  const device = await navigator.mediaDevices.getUserMedia({ audio: true })
  const observed = observe(mode, sending, connections[0], await connections[0].getStats())
  device.getTracks().forEach(track => track.stop())
  if (manifest) observed.simulcast = { ...observed.simulcast, ...manifest }
  if (sending) await announce('observed', {})
  else await wait('observed')
  closing = true
  await room.disconnect()
  return { manifest: observed, times }
}

async function send(room, connect, offset) {
  const { VideoPresets, Track } = LivekitClient
  const { source } = await import(location.href + '/media.mjs')
  const input = await source()
  await connect()
  await Promise.all([
    room.localParticipant.publishTrack(input.stream.getVideoTracks()[0], {
      source: Track.Source.Camera, videoCodec: 'h264', backupCodec: false, simulcast: true,
      videoEncoding: VideoPresets.h720.encoding,
      videoSimulcastLayers: [VideoPresets.h180, VideoPresets.h360]
    }),
    room.localParticipant.publishTrack(input.stream.getAudioTracks()[0], {
      source: Track.Source.Microphone, dtx: false, red: false
    })
  ])
  // LiveKit announces video to subscribers only after receiving publisher RTP,
  // so wait for the receiver to join but not for its subscriptions.
  await wait('joined')
  await announce('origin', { origin_ms: await input.play() + offset })
  await input.finished
  await announce('ended', {})
  await wait('drained')
  return { manifest: await registered() }
}

async function receive(room, connect, offset) {
  const { capture } = await import(location.href + '/media.mjs')
  const tracks = new MediaStream()
  let output
  room.on(LivekitClient.RoomEvent.TrackSubscribed, track => {
    tracks.addTrack(track.mediaStreamTrack)
    if (tracks.getTracks().length === 2) output = capture(tracks)
  })
  await connect()
  await announce('joined', {})
  const { origin_ms } = await wait('origin')
  await wait('ended')
  await new Promise(resolve => setTimeout(resolve, TAIL_MS))
  if (!output) throw Error('missing LiveKit subscription')
  const { video, audio } = await (await output).stop(origin_ms - offset)
  const shift = entry => ({ ...entry, capture_ms: entry.capture_ms + offset })
  const manifest = await registered()
  await announce('drained', {})
  return { manifest, times: { origin_ms, video: video.map(shift), audio: audio.map(shift) } }
}

// Only the role beside the SFU can ask it for the publisher's simulcast layers.
async function registered() {
  const tracks = await published()
  if (!tracks) return
  const video = tracks.filter(track => track.type === 'VIDEO')
  if (video.length !== 1) throw Error('expected one published video track, got ' + video.length)
  console.log('SFU track ' + JSON.stringify(video[0]))
  return { sfu_rids: video[0].layers.map(({ rid }) => rid) }
}
