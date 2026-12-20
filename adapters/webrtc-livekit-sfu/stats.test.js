import { test } from 'node:test'
import assert from 'node:assert/strict'
import './stats.js'

function fixture(mode) {
  const target = '127.0.0.1:1234'
  const listen = '127.0.0.2:4321'
  function report(role) {
    const [address, port] = (mode === role ? listen : target).split(':')
    const stats = new Map([
      ['transport', {id: 'transport', selectedCandidatePairId: 'pair'}],
      ['pair', {state: 'succeeded', localCandidateId: 'local', remoteCandidateId: 'remote'}],
      ['local', {address: '127.0.0.1', port: 2000, protocol: 'udp'}],
      ['remote', {address, port, protocol: 'udp'}],
      ['audio', {mimeType: 'audio/opus'}], ['video', {mimeType: 'video/H264'}]
    ])
    for (const rid of role === 'sender' ? ['q', 'h', 'f', 'mic'] : ['f', 'mic']) {
      const kind = rid === 'mic' ? 'audio' : 'video'
      stats.set(rid, {kind, rid, codecId: kind, transportId: 'transport',
        type: role === 'sender' ? 'outbound-rtp' : 'inbound-rtp',
        framesSent: 5, bytesSent: 100, bytesReceived: 30, remoteId: 'sr-' + rid,
        encoderImplementation: 'enc', decoderImplementation: 'dec'})
      stats.set('sr-' + rid, {type: 'remote-outbound-rtp', bytesSent: 80})
    }
    return stats
  }
  const tx = report('sender'), rx = report('receiver')
  return {tx, rx, read: () => observations({mode, target, listen}, tx, rx)}
}

test('sum every transmitted layer and use SFU reports before receiver loss', () => {
  assert.deepEqual(fixture('sender').read().encoded_bytes, {up: 400})
  assert.deepEqual(fixture('receiver').read().encoded_bytes, {down: 160})
})

test('reject bypass, codec changes, absent layers and missing sender reports', () => {
  for (const change of [
    ({tx}) => tx.get('remote').address = '127.0.0.2',
    ({rx}) => rx.get('remote').address = '127.0.0.1',
    ({rx}) => rx.get('video').mimeType = 'video/VP8',
    ({tx}) => tx.delete('h'),
    ({rx}) => rx.delete('sr-mic')
  ]) {
    const sample = fixture('receiver')
    change(sample)
    assert.throws(sample.read)
  }
})

test('distinguish an unsent RID, a failed ICE pair and an unbundled stream', () => {
  const idle = fixture('sender')
  idle.tx.get('f').framesSent = 0
  assert.throws(idle.read, /unsent.*f/)

  const failed = fixture('receiver')
  failed.rx.get('pair').state = 'failed'
  assert.throws(failed.read, /receiver.*pair.*failed/)

  const split = fixture('receiver')
  split.rx.get('mic').transportId = 'other'
  assert.throws(split.read, /receiver.*video=transport.*audio=other/)
})

test('identify missing transport and selected pair records', () => {
  const transport = fixture('sender')
  transport.tx.delete('transport')
  assert.throws(transport.read, /sender missing transport/)

  const pair = fixture('receiver')
  pair.rx.delete('pair')
  assert.throws(pair.read, /receiver selected ICE pair missing/)
})

test('distinguish missing streams from invalid simulcast identifiers', () => {
  const missing = fixture('sender')
  missing.tx.delete('f')
  assert.throws(missing.read, /stream counts/)

  for (const rid of [undefined, 'h']) {
    const invalid = fixture('sender')
    invalid.tx.get('f').rid = rid
    assert.throws(invalid.read, /invalid simulcast RIDs/)
  }
})
