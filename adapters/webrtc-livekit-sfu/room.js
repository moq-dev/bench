async function benchmark(args) {
  const { Room, RoomEvent, VideoPresets, Track } = LivekitClient
  const { source, capture } = await import(location.href + '/media.mjs')
  const input = await source()
  const peers = {}
  let joining
  let failure
  // LiveKit uses one bundled PC per participant. ICE-lite learns the client
  // address from authenticated checks, never from a signalled host candidate.
  window.RTCPeerConnection = class extends RTCPeerConnection {
    constructor(config) {
      super({ ...config, iceServers: [] })
      if (peers[joining]) throw Error('unexpected additional connection')
      peers[joining] = this
      this.role = joining
      this.remote = args.mode === joining ? args.listen : args.target
      this.addEventListener('icecandidate', event => event.stopImmediatePropagation())
    }
    // LiveKit signals the returned SDP directly. Renegotiation includes
    // gathered host candidates even with trickle events suppressed.
    async createOffer(options) {
      const offer = await super.createOffer(options)
      return { type: offer.type, sdp: strip(offer.sdp) }
    }
    async createAnswer(options) {
      const answer = await super.createAnswer(options)
      return { type: answer.type, sdp: strip(answer.sdp) }
    }
    get localDescription() {
      const desc = super.localDescription
      return desc && new RTCSessionDescription({type: desc.type, sdp: strip(desc.sdp)})
    }
    setLocalDescription(desc) {
      // The SDK appends stereo=1 on renegotiation even for mono publishers.
      // Keep Opus's mono default for the shared 48 kHz track processor.
      if (this.role === 'receiver' && desc?.sdp) desc.sdp = desc.sdp.replace(/;stereo=1\b/g, '')
      return super.setLocalDescription(desc)
    }
    setRemoteDescription(desc) {
      return super.setRemoteDescription({ type: desc.type, sdp: strip(desc.sdp) })
    }
    addIceCandidate(candidate) {
      if (!candidate?.candidate) return Promise.resolve()
      const parts = candidate.candidate.split(' ')
      if (parts[2].toLowerCase() !== 'udp' || parts[4] + ':' + parts[5] !== args.target) {
        failure = Error('unexpected SFU candidate ' + candidate.candidate)
        return Promise.reject(failure)
      }
      ;[parts[4], parts[5]] = this.remote.split(':')
      return super.addIceCandidate({ sdpMid: candidate.sdpMid, sdpMLineIndex: candidate.sdpMLineIndex, candidate: parts.join(' ') })
    }
  }
  function strip(sdp) {
    return sdp.replace(/^a=candidate:.*\r\n/gm, '')
  }
  let output
  const tracks = new MediaStream()
  const receiver = new Room()
  receiver.on(RoomEvent.TrackSubscribed, track => {
    tracks.addTrack(track.mediaStreamTrack)
    if (tracks.getAudioTracks().length && tracks.getVideoTracks().length) output = capture(tracks)
  })
  const sender = new Room({ dynacast: false })
  for (const [role, room] of Object.entries({ receiver, sender })) {
    joining = role
    room.on(RoomEvent.Reconnecting, () => failure = Error('unexpected reconnect'))
    await room.connect(args.url, args[role], { autoSubscribe: role === 'receiver' })
  }
  await Promise.all([
    sender.localParticipant.publishTrack(input.stream.getVideoTracks()[0], {
      source: Track.Source.Camera, videoCodec: 'h264', simulcast: true,
      videoEncoding: VideoPresets.h720.encoding,
      videoSimulcastLayers: [VideoPresets.h180, VideoPresets.h360]
    }),
    sender.localParticipant.publishTrack(input.stream.getAudioTracks()[0], {
      source: Track.Source.Microphone, dtx: false, red: false
    })
  ])
  // LiveKit announces video to subscribers only after receiving publisher RTP.
  const origin = await input.play()
  await new Promise(resolve => setTimeout(resolve, 1000))
  if (!output) throw Error('missing LiveKit subscription')
  const times = await (await output).stop(origin)
  if (failure) throw failure
  // Chromium exposes implementation names only during active device capture.
  // Open an unpublished fake mic after playout so ICE gathering stays isolated.
  await revealBackends()
  const devices = await navigator.mediaDevices.getUserMedia({audio: true})
  const manifest = observations(args, await peers.sender.getStats(), await peers.receiver.getStats())
  devices.getTracks().forEach(track => track.stop())
  await Promise.all([sender.disconnect(), receiver.disconnect()])
  return {manifest, times}
}
