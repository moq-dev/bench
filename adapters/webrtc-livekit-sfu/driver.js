import { chromium } from 'playwright-core'
import { createServer } from 'node:http'
import { createReadStream, createWriteStream, readFileSync, writeFileSync } from 'node:fs'
import { once } from 'node:events'
import { pipeline } from 'node:stream/promises'
import { randomUUID } from 'node:crypto'

const args = JSON.parse(readFileSync(0))
const root = '/' + randomUUID()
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
        await pipeline(req, createWriteStream(args.pcm))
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
const browser = await chromium.launch({ executablePath: args.chrome, args: [
  '--use-fake-device-for-media-stream', '--allow-loopback-in-peer-connection', '--autoplay-policy=no-user-gesture-required',
  '--disable-features=WebRtcHideLocalIpsWithMdns'
] })
try {
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const page = await browser.newPage()
  await page.exposeFunction('revealBackends', () => page.context().grantPermissions(['microphone']))
  page.on('console', msg => console.error(msg.text().replace(/access_token=[^&]+/g, 'redacted')))
  const failed = new Promise((_, reject) => page.on('pageerror', reject))
  await page.goto('http://127.0.0.1:' + server.address().port + root)
  for (const path of ['node_modules/livekit-client/dist/livekit-client.umd.js', 'stats.js', 'room.js'])
    await page.addScriptTag({ path: import.meta.dirname + '/' + path })
  const { manifest, times } = await Promise.race([failed, page.evaluate(options => benchmark(options), args)])
  manifest.versions = { chromium: browser.version(), livekit: args.version }
  writeFileSync(args.manifest_out, JSON.stringify(manifest))
  writeFileSync(args.timestamps_out, JSON.stringify(times))
} finally {
  await browser.close()
  server.close()
}
