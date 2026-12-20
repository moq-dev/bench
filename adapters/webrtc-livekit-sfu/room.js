async function benchmark(args) {
  const { Room, RoomEvent, VideoPresets, Track } = LivekitClient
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
      this.remote = args.mode === joining ? args.listen : args.target
      this.addEventListener('icecandidate', event => event.stopImmediatePropagation())
    }
    get localDescription() {
      const desc = super.localDescription
      return desc && new RTCSessionDescription({type: desc.type, sdp: strip(desc.sdp)})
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
  const tracks = {}
  const receiver = new Room()
  receiver.on(RoomEvent.TrackSubscribed, track => tracks[track.kind] = track.mediaStreamTrack)
  const sender = new Room({ dynacast: false })
  for (const [role, room] of Object.entries({ receiver, sender })) {
    joining = role
    room.on(RoomEvent.Reconnecting, () => failure = Error('unexpected reconnect'))
    await room.connect(args.url, args[role], { autoSubscribe: role === 'receiver' })
  }
  const video = new MediaStreamTrackGenerator({ kind: 'video' })
  const writer = video.writable.getWriter()
  const ctx = new AudioContext({sampleRate: 48000})
  const audio = ctx.createMediaStreamDestination()
  audio.channelCount = 1
  const source = ctx.createBufferSource()
  source.buffer = await ctx.decodeAudioData(await (await fetch(location.href + '/audio')).arrayBuffer())
  source.connect(audio)
  await Promise.all([
    sender.localParticipant.publishTrack(video, {
      source: Track.Source.Camera, videoCodec: 'h264', simulcast: true,
      videoEncoding: VideoPresets.h720.encoding,
      videoSimulcastLayers: [VideoPresets.h180, VideoPresets.h360]
    }),
    sender.localParticipant.publishTrack(audio.stream.getAudioTracks()[0], {
      source: Track.Source.Microphone, dtx: false, red: false
    })
  ])
  const width = 1280, height = 720
  const frameSize = width * height * 3 / 2
  const header = new TextEncoder().encode('YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n')
  const marker = new TextEncoder().encode('FRAME\n')
  const input = (await fetch(location.href + '/video')).body.getReader()
  let chunk = new Uint8Array()
  async function read(length) {
    const bytes = new Uint8Array(length)
    for (let offset = 0; offset < length;) {
      if (!chunk.length) {
        const next = await input.read()
        if (next.done) throw Error('short Y4M')
        chunk = next.value
      }
      const size = Math.min(chunk.length, length - offset)
      bytes.set(chunk.subarray(0, size), offset)
      offset += size
      chunk = chunk.subarray(size)
    }
    return bytes
  }
  async function expect(pattern) {
    if (!(await read(pattern.length)).every((b, i) => b === pattern[i])) throw Error('invalid Y4M')
  }
  await expect(header)
  async function upload(body) {
    if (!(await fetch(location.href + '/video', {method: 'POST', body})).ok)
      throw Error('video upload failed')
  }
  const samples = []
  let audioStart
  const times = { video_ms: [], audio: [] }
  await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([`
    registerProcessor('record', class extends AudioWorkletProcessor {
      process([input]) {
        this.port.postMessage([currentTime, input[0] ?? new Float32Array(128)])
        return true
      }
    })`], {type: 'application/javascript'})))
  const recorder = new AudioWorkletNode(ctx, 'record')
  recorder.port.onmessage = ({data: [t, block]}) => {
    if (audioStart === undefined || t < audioStart) return
    if (!samples.length) times.audio.push({sample: 0, capture_ms: times.origin_ms + (t - audioStart) * 1000})
    samples.push(block)
  }
  const clock = () => performance.now()
  let recording = true
  let pending = Promise.resolve()
  const playout = new Audio()
  playout.muted = true
  const display = document.createElement('video')
  display.muted = true
  document.body.append(display)
  function present(now, metadata) {
    if (!recording) return
    display.requestVideoFrameCallback(present)
    const time = metadata.presentationTime
    const frame = new VideoFrame(display)
    const {displayWidth: w, displayHeight: h} = frame
    if (frame.format !== 'I420') throw Error('unexpected video format ' + frame.format)
    const buffer = new Uint8Array(frame.allocationSize())
    const copying = frame.copyTo(buffer)
    frame.close()
    pending = pending.then(async () => {
      const planes = await copying
      let pixels = buffer
      if (w !== width || h !== height) {
        pixels = new Uint8Array(frameSize)
        let index = 0
        for (const [i, plane] of planes.entries()) {
          const scale = i === 0 ? 1 : 2
          for (let y = 0; y < height / scale; y++) {
            const row = plane.offset + Math.floor(y * h / height) * plane.stride
            for (let x = 0; x < width / scale; x++)
              pixels[index++] = buffer[row + Math.floor(x * w / width)]
          }
        }
      }
      await upload(new Blob([marker, pixels]))
      times.video_ms.push(time)
    })
  }
  function attach(track) {
    const stream = new MediaStream([track])
    if (track.kind === 'audio') {
      // Chromium needs a playing media element to pull remote WebRTC audio.
      playout.srcObject = stream
      playout.play()
      ctx.createMediaStreamSource(stream).connect(recorder).connect(ctx.destination)
    } else {
      display.srcObject = stream
      display.requestVideoFrameCallback(present)
      display.play()
    }
  }
  receiver.on(RoomEvent.TrackSubscribed, track => attach(track.mediaStreamTrack))
  Object.values(tracks).forEach(attach)
  await upload(header)
  await ctx.resume()
  times.origin_ms = clock()
  audioStart = ctx.currentTime
  source.start(audioStart)
  for (let i = 0; i < Math.round(source.buffer.duration * 30); i++) {
    await expect(marker)
    const bytes = await read(frameSize)
    const scheduled = times.origin_ms + i * 1000 / 30
    await new Promise(resolve => setTimeout(resolve, scheduled - clock()))
    const frame = new VideoFrame(bytes, {format: 'I420', codedWidth: width, codedHeight: height,
      timestamp: Math.round(scheduled * 1000)})
    await writer.write(frame)
    frame.close()
    if (failure) throw failure
  }
  await new Promise(resolve => setTimeout(resolve, 1000))
  recording = false
  recorder.disconnect()
  await pending
  const pcm = new Int16Array(samples.length * 128)
  samples.forEach((block, i) => block.forEach((v, j) =>
    pcm[i * 128 + j] = Math.round(Math.max(-32768, Math.min(32767, v * 32768)))))
  if (!(await fetch(location.href + '/audio', {method: 'POST', body: pcm})).ok)
    throw Error('audio upload failed')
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
