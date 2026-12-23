// Run one role's LiveKit client and exchange its signaling through the control directory.
import { chromium } from 'playwright-core'
import { createServer } from 'node:http'
import { createConnection, createServer as createProxy } from 'node:net'
import { createReadStream, createWriteStream, existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { once } from 'node:events'
import { join } from 'node:path'
import { pipeline } from 'node:stream/promises'
import { randomUUID } from 'node:crypto'
import { setTimeout as sleep } from 'node:timers/promises'

const args = JSON.parse(readFileSync(0))
const root = '/' + randomUUID()
const monotonic = () => Number(process.hrtime.bigint()) / 1e6

function write(path, value) {
  writeFileSync(path + '.tmp', JSON.stringify(value))
  renameSync(path + '.tmp', path)
}
const announce = (name, value) => write(join(args.control_dir, name + '.json'), value)
// The runner bounds this and stops both roles once either fails.
async function wait(name) {
  const path = join(args.control_dir, name + '.json')
  while (!existsSync(path)) await sleep(5)
  return JSON.parse(readFileSync(path))
}

const server = createServer(async (req, res) => {
  try {
    if (req.url === root) {
      res.setHeader('Content-Type', 'text/html')
      return res.end('<!doctype html>')
    }
    const path = req.url.slice(root.length + 1)
    if (req.url.startsWith(root + '/')) {
      if (req.method === 'GET') {
        if (['media.mjs', 'worker.mjs', 'audio.mjs'].includes(path)) {
          res.setHeader('Content-Type', 'text/javascript')
          return await pipeline(createReadStream(import.meta.dirname + '/../chromium/' + path), res)
        }
        if (path === 'video' || path === 'pcm')
          return await pipeline(createReadStream(args['input_' + path]), res)
      }
      if (req.method === 'POST' && path === 'pcm') {
        await pipeline(req, createWriteStream(args.output_pcm))
        return res.end()
      }
      if (req.method === 'POST' && path === 'frame') {
        // The worker awaits each acknowledgement. Frame stdout for the Python writer.
        const length = Number(req.headers['content-length'])
        if (!Number.isInteger(length) || length < 4 || length > 4 + 1280 * 720 * 1.5)
          throw Error('invalid frame length')
        const header = Buffer.alloc(4)
        header.writeUInt32LE(length)
        process.stdout.write(header)
        for await (const chunk of req) {
          if (!process.stdout.write(chunk)) await once(process.stdout, 'drain')
        }
        return res.end()
      }
    }
    res.writeHead(404).end()
  } catch (e) {
    console.error(e)
    res.destroy()
  }
})

// The signaling WebSocket crosses between the namespaces on a Unix socket.
const socket = join(args.control_dir, 'signal.sock')
const peer = args.role === 'peer'
const signal = new URL(args.signal)
const proxy = createProxy(near => {
  const far = createConnection(peer ? { host: signal.hostname, port: signal.port } : { path: socket })
  near.on('error', () => far.destroy()).pipe(far)
  far.on('error', () => near.destroy()).pipe(near)
})
proxy.listen(peer ? { path: socket } : { host: signal.hostname, port: signal.port })
await once(proxy, 'listening')
if (peer) announce('session', args.session)
const { tokens } = await wait('session')

const flags = ['--use-fake-device-for-media-stream', '--autoplay-policy=no-user-gesture-required',
  '--disable-features=WebRtcHideLocalIpsWithMdns']
if (peer) flags.push('--allow-loopback-in-peer-connection')
const browser = await chromium.launch({ executablePath: args.chrome, args: flags })
try {
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const context = await browser.newContext()
  // Chromium gathers and reports interface addresses only with a device permission.
  await context.grantPermissions(['microphone'])
  const page = await context.newPage()
  page.on('console', msg => console.error(args.role, msg.text().replace(/access_token=[^&]+/g, 'redacted')))
  const failed = new Promise((_, reject) => page.on('pageerror', reject).on('crash', () => reject(Error('page crashed'))))
  failed.catch(() => {})
  await page.goto('http://127.0.0.1:' + server.address().port + root)
  for (const path of ['node_modules/livekit-client/dist/livekit-client.umd.js', 'stats.js', 'room.js'])
    await page.addScriptTag({ path: import.meta.dirname + '/' + path })

  // Workers share the page's process and clock. Keep the tightest reading.
  let clock
  for (let i = 0; i < 30; i++) {
    const before = monotonic()
    const now = await page.evaluate(() => performance.timeOrigin + performance.now())
    const rtt = monotonic() - before
    if (!clock || rtt < clock.rtt) clock = { rtt, offset: before + rtt / 2 - now }
  }
  if (clock.rtt > 10) throw Error(`cannot place the page on the host clock: ${clock.rtt} ms round trip`)

  await page.exposeFunction('announce', announce)
  await page.exposeFunction('wait', wait)
  await page.exposeFunction('published', async () => {
    // Ask the SFU itself which layers the publisher's track registered.
    if (!peer) return null
    const response = await fetch(`http://${signal.host}/twirp/livekit.RoomService/ListParticipants`, {
      method: 'POST', body: JSON.stringify({ room: 'bench' }),
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + tokens.admin },
    })
    if (!response.ok) throw Error('RoomService ' + response.status + ' ' + await response.text())
    return (await response.json()).participants.flatMap(({ tracks }) => tracks ?? [])
  })
  const sending = args.input_video !== undefined
  const options = {
    mode: args.mode, sending, url: args.signal, offset: clock.offset,
    token: tokens[sending ? 'sender' : 'receiver'],
  }
  const { manifest, times } = await Promise.race([failed, page.evaluate(options => benchmark(options), options)])
  manifest.versions = { chromium: browser.version(), ...args.session?.versions }
  manifest.clock_error_ms = { [args.role]: clock.rtt / 2 }
  write(args.manifest_out, manifest)
  if (!sending) write(args.timestamps_out, times)
  // The SFU must outlive the client on the impaired link.
  if (peer) await wait('impaired')
  else announce('impaired', {})
} finally {
  await browser.close()
  server.close()
  proxy.close()
}
