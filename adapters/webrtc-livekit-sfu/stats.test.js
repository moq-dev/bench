import { test } from 'node:test'
import assert from 'node:assert/strict'
import './stats.js'

const RIDS = ['q', 'h', 'f']
const video = (direction, rids, extra = '') => [
  'm=video 9 UDP/TLS/RTP/SAVPF 102 103', 'a=mid:8', 'a=rtpmap:102 H264/90000', 'a=rtpmap:103 rtx/90000',
  ...RIDS.map(rid => `a=rid:${rid} ${direction}`), `a=simulcast:${direction} ${rids}`, extra, ''
].join('\r\n')
// The SDK keeps idle sections for tracks it might receive.
const audio = 'm=audio 9 UDP/TLS/RTP/SAVPF 63 111\r\na=mid:5\r\na=rtpmap:63 red/48000/2\r\na=rtpmap:111 opus/48000/2\r\n'
const idle = 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:3\r\na=rtpmap:96 VP8/90000\r\n'

function fixture(sending, mode = sending ? 'sender' : 'receiver') {
  const report = new Map([
    ['transport', { id: 'transport', selectedCandidatePairId: 'pair', iceState: 'connected', dtlsState: 'connected' }],
    ['pair', { state: 'succeeded', localCandidateId: 'local', remoteCandidateId: 'remote' }],
    ['local', { address: '10.231.0.1', port: 2000, protocol: 'udp' }],
    ['remote', { address: '10.231.0.2', port: 7882, protocol: 'udp' }],
    ['audio', { mimeType: 'audio/opus', sdpFmtpLine: 'usedtx=1' }], ['video', { mimeType: 'video/H264' }]
  ])
  for (const id of sending ? ['f', 'q', 'h', 'mic'] : ['camera', 'mic']) {
    const kind = id === 'mic' ? 'audio' : 'video'
    report.set(id, {
      id, mid: id === 'mic' ? '5' : '8', packetsReceived: 9, packetsDiscarded: 8, type: sending ? 'outbound-rtp' : 'inbound-rtp', kind, rid: RIDS.includes(id) ? id : undefined,
      active: true, codecId: kind, transportId: 'transport', framesSent: 5, bytesSent: 100, bytesReceived: 30,
      encoderImplementation: 'enc', decoderImplementation: 'dec', remoteId: 'sr-' + id, frameHeight: 180,
      qualityLimitationReason: 'none', qualityLimitationDurations: { none: 1 }
    })
    report.set('sr-' + id, { type: 'remote-outbound-rtp', bytesSent: 80 })
  }
  const encodings = RIDS.map((rid, i) => ({ rid, active: true, scaleResolutionDownBy: 4 >> i }))
  const sender = { track: { kind: 'video' }, getParameters: () => ({ encodings }) }
  const connection = {
    getTransceivers: () => [{ mid: '3', sender: { track: null } }, { mid: '8', sender }],
    getReceivers: () => [{ jitterBufferTarget: null }, { jitterBufferTarget: null }],
    currentLocalDescription: { sdp: idle + video('send', 'q;h;f') },
    currentRemoteDescription: { sdp: idle + audio + video('recv', 'q;h;f') }
  }
  const ended = new Map([...report].map(([id, stats]) => [id, { ...stats }]))
  return { report, connection, read: (budget = null) => observe(mode, sending, connection, report, ended, budget) }
}

test('only the role that offers media to the impaired leg counts its bytes', () => {
  assert.deepEqual(fixture(true).read().encoded_bytes, { up: 400 })
  assert.equal(fixture(false, 'sender').read().encoded_bytes, undefined)
  // The SFU's own counters, not what survived the link.
  assert.deepEqual(fixture(false).read().encoded_bytes, { down: 160 })
  assert.equal(fixture(true, 'receiver').read().encoded_bytes, undefined)
})

test('report the selected path and every negotiated RID', () => {
  const { ice_pair, transport, simulcast } = fixture(true).read()
  assert.equal(transport, 'webrtc-udp')
  assert.deepEqual(ice_pair, { local: '10.231.0.1:2000', remote: '10.231.0.2:7882' })
  assert.deepEqual(simulcast.encodings.map(e => [e.rid, e.scale_resolution_down_by]), [['q', 4], ['h', 2], ['f', 1]])
  assert.deepEqual(simulcast.sdp_rids, RIDS)
  assert.deepEqual(simulcast.sdp_video_codecs, ['h264'])
  assert.deepEqual(simulcast.layers.map(l => [l.rid, l.codec]), [['f', 'video/h264'], ['q', 'video/h264'], ['h', 'video/h264']])
})

test('show RED, which stats name only as the Opus inside', () => {
  const negotiated = { sdp_codecs: ['red', 'opus'], opus_fmtp: 'usedtx=1' }
  const { audio_codec, audio } = fixture(true).read()
  assert.equal(audio_codec, 'opus')
  assert.deepEqual(audio, { sent: negotiated })
  assert.deepEqual(fixture(false).read().audio, { received: { ...negotiated, packets_received: 9, packets_discarded: 8 } })
})

test('expose RIDs and codecs that the SFU did not accept', () => {
  const refused = fixture(true)
  refused.connection.currentRemoteDescription.sdp = idle + audio + video('recv', 'q;~h;f', 'a=rtpmap:104 VP8/90000').replace('102 103', '102 103 104')
  const { simulcast } = refused.read()
  assert.deepEqual(simulcast.sdp_rids, ['q', 'f'])
  assert.deepEqual(simulcast.sdp_video_codecs, ['h264', 'vp8'])

  const single = fixture(true)
  single.connection.currentRemoteDescription.sdp = idle + audio + video('recv', 'q;h;f').replace(/a=simulcast.*\r\n/, '')
  assert.deepEqual(single.read().simulcast.sdp_rids, [])
})

test('report a dormant layer without a codec or encoder', () => {
  const { report, read } = fixture(true)
  Object.assign(report.get('f'), { framesSent: 0, bytesSent: 0, codecId: undefined, encoderImplementation: undefined })
  const manifest = read()
  assert.equal(manifest.encoder, 'enc')
  assert.equal(manifest.video_codec, 'h264')
  const [layer] = manifest.simulcast.layers
  assert.deepEqual([layer.rid, layer.frames_sent, layer.codec, layer.encoder], ['f', 0, undefined, undefined])
})

test('accept a selected pair whose latest check was lost', () => {
  const { report, read } = fixture(true)
  report.get('pair').state = 'in-progress'
  assert.equal(read().ice_pair.remote, '10.231.0.2:7882')
})

test('keep the size a layer had before it went idle', () => {
  const { report, read } = fixture(true)
  for (const rid of RIDS) delete report.get(rid).frameHeight
  assert.deepEqual(read().simulcast.layers.map(l => l.frame_height), [180, 180, 180])
})

test('reject incomplete or inconsistent observations', () => {
  for (const [sending, change, reason] of [
    [true, r => r.delete('h'), /unexpected streams/],
    [true, r => r.set('other', { mimeType: 'video/VP8' }) && (r.get('h').codecId = 'other'), /unexpected video codecs/],
    [true, r => r.delete('transport'), /missing transport/],
    [true, r => r.get('transport').iceState = 'disconnected', /ice=disconnected/],
    [true, r => r.get('transport').dtlsState = 'failed', /dtls=failed/],
    [true, r => r.delete('pair'), /ICE pair missing/],
    [false, r => r.get('mic').transportId = 'other', /invalid bundle.*audio.*other/],
    [false, r => r.get('remote').protocol = 'tcp', /mixed ICE protocols/],
    [false, r => r.delete('sr-mic'), /missing RTP sender counters/]
  ]) {
    const { report, read } = fixture(sending)
    change(report)
    assert.throws(read, reason)
  }
})

test('read latency_budget from live RTCRtpReceiver.jitterBufferTarget and keep max null', () => {
  const unset = fixture(false)
  assert.deepEqual(unset.read({ minLatencyMs: 200, maxLatencyMs: 1000 }).latency_budget, {
    requested_min_ms: 200, requested_max_ms: 1000, applied_min_ms: null, applied_max_ms: null,
  })
  const set = fixture(false)
  set.connection.getReceivers = () => [{ jitterBufferTarget: 200 }, { jitterBufferTarget: 200 }]
  assert.deepEqual(set.read({ minLatencyMs: 200, maxLatencyMs: 1000 }).latency_budget, {
    requested_min_ms: 200, requested_max_ms: 1000, applied_min_ms: 200, applied_max_ms: null,
  })
})
