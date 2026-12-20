// Resolve both legs through the transport referenced by the actual RTP streams.
globalThis.observations = function observations({mode, target, listen}, tx, rx) {
  const rows = (report, type) => [...report.values()].filter(s => s.type === type)
  const sent = rows(tx, 'outbound-rtp')
  const received = rows(rx, 'inbound-rtp')
  const layers = sent.filter(s => s.kind === 'video')
  const video = received.find(s => s.kind === 'video')
  function rejectLayers(reason) {
    const counters = layers.map(({rid, framesSent, bytesSent, codecId}) => ({rid, framesSent, bytesSent, codecId}))
    throw Error(reason + ' ' + JSON.stringify(counters))
  }
  if (sent.length !== 4 || received.length !== 2 || layers.length !== 3)
    rejectLayers(`unexpected stream counts sent=${sent.length} received=${received.length}`)
  if (new Set(layers.map(s => s.rid)).size !== 3 || layers.some(s => !s.rid))
    rejectLayers('invalid simulcast RIDs')
  if (layers.some(s => !s.framesSent)) rejectLayers('unsent simulcast RIDs')
  function leg(role, report, streams) {
    const remote = mode === role ? listen : target
    const transport = report.get(streams[0].transportId)
    if (!transport) throw Error(role + ' missing transport ' + streams[0].transportId)
    if (streams.some(s => s.transportId !== transport.id)) {
      const ids = streams.map(s => s.kind + '=' + s.transportId + (s.rid ? '/' + s.rid : ''))
      throw Error(role + ' invalid bundle ' + ids.join(','))
    }
    const pair = report.get(transport.selectedCandidatePairId)
    if (pair?.state !== 'succeeded')
      throw Error(`${role} selected ICE pair ${pair?.state ?? 'missing'} ice=${transport.iceState} dtls=${transport.dtlsState}`)
    const local = report.get(pair.localCandidateId)
    const peer = report.get(pair.remoteCandidateId)
    const address = c => c.address + ':' + c.port
    if (local.protocol !== 'udp' || peer.protocol !== local.protocol ||
        local.address !== '127.0.0.1' || address(peer) !== remote)
      throw Error('unexpected ICE pair ' + address(local) + ' -> ' + address(peer))
    return { local: address(local), remote: address(peer), protocol: peer.protocol }
  }
  const legs = {
    sender: leg('sender', tx, sent),
    receiver: leg('receiver', rx, received)
  }
  function codec(kind) {
    const observed = new Set()
    for (const [report, streams] of [[tx, sent], [rx, received]]) {
      const media = streams.filter(s => s.kind === kind)
      if (!media.length) throw Error('missing ' + kind)
      for (const s of media) observed.add(report.get(s.codecId).mimeType.toLowerCase())
    }
    if (observed.size !== 1 || !observed.has(kind === 'audio' ? 'audio/opus' : 'video/h264'))
      throw Error('unexpected codecs ' + [...observed])
    return [...observed][0].split('/')[1]
  }
  // Remote outbound counters come from the SFU's RTCP sender reports, before loss.
  const outbound = mode === 'sender' ? sent : received.map(s => rx.get(s.remoteId))
  if (outbound.some(s => !s?.bytesSent)) throw Error('missing RTP sender counters')
  const bytes = outbound.reduce((sum, s) => sum + s.bytesSent, 0)
  const encoder = layers[0].encoderImplementation
  const decoder = video.decoderImplementation
  if (!encoder || !decoder || layers.some(s => s.encoderImplementation !== encoder))
    throw Error('missing or inconsistent backend ' + encoder + '/' + decoder)
  return {
    adapter: 'webrtc-livekit-sfu', mode, topology: 'sfu', transport: 'webrtc-' + legs[mode].protocol,
    video_codec: codec('video'), audio_codec: codec('audio'), encoder, decoder,
    ice_pair: legs[mode], legs, encoded_bytes: mode === 'sender' ? {up: bytes} : {down: bytes},
    audio_energy: {
      sent: rows(tx, "media-source").find(s => s.kind === "audio")?.totalAudioEnergy,
      received: received.find(s => s.kind === "audio").totalAudioEnergy
    },
    layers: layers.map(({rid, frameWidth, frameHeight, framesSent, bytesSent, qualityLimitationDurations}) =>
      ({rid, frameWidth, frameHeight, framesSent, bytesSent, qualityLimitationDurations}))
  }
}
