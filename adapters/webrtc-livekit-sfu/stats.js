// Report one role's end of the call from its live connection. The sender also
// passes its stats from the end of the clip, since idle layers lose their size.
globalThis.observe = function observe(mode, sending, connection, report, ended, budget = null) {
  const rows = type => [...report.values()].filter(s => s.type === type)
  const streams = rows(sending ? 'outbound-rtp' : 'inbound-rtp')
  const media = kind => streams.filter(s => s.kind === kind)
  if (media('audio').length !== 1 || media('video').length !== (sending ? 3 : 1))
    throw Error('unexpected streams ' + JSON.stringify(streams.map(({ kind, rid, codecId }) => ({ kind, rid, codecId }))))

  const { protocol, ...ice_pair } = pair(report, streams)
  const mime = s => report.get(s.codecId)?.mimeType.toLowerCase()
  function codec(kind) {
    // A layer that never sent has no codec yet.
    const [name, other] = new Set(media(kind).map(mime).filter(Boolean))
    if (!name || other) throw Error(`unexpected ${kind} codecs ${name} ${other}`)
    return name.split('/')[1]
  }
  const manifest = {
    adapter: 'webrtc-livekit-sfu', mode, topology: 'sfu', transport: 'webrtc-' + protocol,
    video_codec: codec('video'), audio_codec: codec('audio'), ice_pair
  }
  // Stats name the codec inside RED, so report what the SFU answered, preferred first.
  const [microphone] = media('audio')
  const section = mediaSection(connection.currentRemoteDescription.sdp, microphone.mid)
  const audio = { sdp_codecs: payloads(section), opus_fmtp: report.get(microphone.codecId).sdpFmtpLine }
  if (!sending) {
    // Chromium discards each redundant copy it did not need.
    const { packetsReceived: packets_received, packetsDiscarded: packets_discarded } = microphone
    manifest.audio = { received: { ...audio, packets_received, packets_discarded } }
    manifest.decoder = media('video')[0].decoderImplementation
    manifest.audio_energy = { received: media('audio')[0].totalAudioEnergy }
    if (mode === 'receiver') {
      // The SFU's RTCP sender reports count what it sent before loss.
      const sent = streams.map(s => report.get(s.remoteId)?.bytesSent)
      if (!sent.every(bytes => bytes > 0)) throw Error('missing RTP sender counters')
      manifest.encoded_bytes = { down: sent.reduce((sum, bytes) => sum + bytes) }
    }
    if (budget && (budget.minLatencyMs !== null || budget.maxLatencyMs !== null)) {
      // Read back the live jitterBufferTarget floor from Chromium's RTCRtpReceivers.
      const targets = (connection.getReceivers?.() ?? [])
        .map(r => r.jitterBufferTarget)
        .filter(v => typeof v === 'number' && Number.isFinite(v))
      manifest.latency_budget = {
        requested_min_ms: budget.minLatencyMs,
        requested_max_ms: budget.maxLatencyMs,
        applied_min_ms: budget.minLatencyMs !== null && targets.length ? Math.round(Math.max(...targets)) : null,
        applied_max_ms: null,
      }
    }
    return manifest
  }

  manifest.audio = { sent: audio }
  const layers = media('video')
  // Dormant layers may not name an encoder. The runner checks that the rest agree.
  manifest.encoder = layers.map(s => s.encoderImplementation).find(Boolean)
  manifest.audio_energy = { sent: rows('media-source').find(s => s.kind === 'audio')?.totalAudioEnergy }
  if (mode === 'sender') manifest.encoded_bytes = { up: streams.reduce((sum, s) => sum + s.bytesSent, 0) }
  const { sender, mid } = connection.getTransceivers().find(({ sender }) => sender.track?.kind === 'video')
  manifest.simulcast = {
    encodings: sender.getParameters().encodings.map(({ rid, active, scaleResolutionDownBy, maxBitrate, maxFramerate }) =>
      ({ rid, active, scale_resolution_down_by: scaleResolutionDownBy, max_bitrate: maxBitrate, max_framerate: maxFramerate })),
    ...negotiated(mid, connection.currentLocalDescription.sdp, connection.currentRemoteDescription.sdp),
    layers: layers.map(s => ({
      rid: s.rid, active: s.active, codec: mime(s), encoder: s.encoderImplementation,
      frames_sent: s.framesSent, bytes_sent: s.bytesSent,
      frame_width: ended.get(s.id)?.frameWidth, frame_height: ended.get(s.id)?.frameHeight,
      quality_limitation_reason: s.qualityLimitationReason, quality_limitation_durations: s.qualityLimitationDurations
    }))
  }
  return manifest
}

// Resolve the path through the transport that carried the actual RTP streams.
function pair(report, streams) {
  const transport = report.get(streams[0].transportId)
  if (!transport) throw Error('missing transport ' + streams[0].transportId)
  if (streams.some(s => s.transportId !== transport.id))
    throw Error('invalid bundle ' + streams.map(s => `${s.kind}/${s.rid}=${s.transportId}`))
  const selected = report.get(transport.selectedCandidatePairId)
  // A pair drops back to in-progress whenever the link loses its latest check, so trust the transport.
  if (!selected || !['connected', 'completed'].includes(transport.iceState) || transport.dtlsState !== 'connected')
    throw Error(`selected ICE pair ${selected?.state ?? 'missing'} ice=${transport.iceState} dtls=${transport.dtlsState}`)
  const local = report.get(selected.localCandidateId)
  const remote = report.get(selected.remoteCandidateId)
  if (local.protocol !== remote.protocol) throw Error(`mixed ICE protocols ${local.protocol} ${remote.protocol}`)
  const address = c => c.address + ':' + c.port
  return { local: address(local), remote: address(remote), protocol: local.protocol }
}

// Pick one track's section. The SDK also negotiates idle ones for tracks it might receive.
const mediaSection = (sdp, mid) => sdp.split(/^(?=m=)/m).find(section => section.split('\r\n').includes('a=mid:' + mid))

// Name a section's codecs in order of preference.
function payloads(section) {
  const names = new Map([...section.matchAll(/^a=rtpmap:(\d+) ([^/]+)/gm)].map(m => [m[1], m[2].toLowerCase()]))
  return [...new Set(section.match(/^m=\S+ \S+ \S+ (.*)/)[1].trim().split(' ').map(payload => names.get(payload)))]
}

// Read the simulcast RIDs and codecs that the publisher offered and the SFU accepted.
function negotiated(mid, local, remote) {
  const [offer, answer] = [local, remote].map(sdp => mediaSection(sdp, mid))
  function rids(section, direction) {
    const line = section.match(new RegExp(`^a=simulcast:.*?\\b${direction} (\\S+)`, 'm'))?.[1] ?? ''
    const declared = new Set([...section.matchAll(new RegExp(`^a=rid:(\\S+) ${direction}\\b`, 'gm'))].map(m => m[1]))
    // A leading ~ marks a layer paused from the start.
    return line.split(/[;,]/).filter(rid => !rid.startsWith('~') && declared.has(rid))
  }
  const accepted = new Set(rids(answer, 'recv'))
  return {
    sdp_rids: rids(offer, 'send').filter(rid => accepted.has(rid)),
    sdp_video_codecs: payloads(answer).filter(name => !/^(rtx|red|ulpfec|flexfec.*)$/.test(name))
  }
}
