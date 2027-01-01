// Optional browser regression. Serve the built BuckyOS frontend entirely in memory.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'
import { inspectDesktop } from '../deploy/buckyos/desktop.mjs'

const driver = process.env.USDBNODE_PLAYWRIGHT_MODULE
test('Desktop launches the real console with a #bfp nonce and renews snapshots', {
  skip: !driver && 'Set USDBNODE_PLAYWRIGHT_MODULE to a Playwright index.mjs and run make app-build',
}, async () => {
  const { chromium } = await import(pathToFileURL(driver))
  const browser = await chromium.launch({ executablePath: process.env.USDBNODE_TEST_CHROMIUM })
  try {
    const page = await browser.newPage()
    const origin = 'https://lab.example.test'
    const app = 'https://usdbnode.lab.example.test'
    const sample = JSON.parse(await readFile(new URL('../contracts/examples/ready.json', import.meta.url)))
    const target = { nodeId: sample.node_id, chainId: sample.network.chain_id }
    const id = 'a'.repeat(32)
    const alias = sample.network.bundle + ' · ' + sample.node_id.slice(-8)
    let requests = 0
    await page.route('**/*', async route => {
      const u = new URL(route.request().url())
      if (u.origin === origin) return route.fulfill({ contentType: 'text/html', body: `
        <div data-testid="desktop-taskbar"><button data-testid="taskbar-all-apps">Apps</button></div>
        <button data-testid="all-apps-item-usdbnode" onclick="document.querySelector('iframe').src='${app}/#bfp=11ee-1234'">USDB Node</button>
        <iframe height="680" width="890"></iframe>` })
      if (u.origin !== app) return route.abort()
      const path = u.pathname
      if (path === '/api/v1/session') return route.fulfill({ json: { proof: 'fixture', expires_in: 600 } })
      if (path === '/api/v1/connections') return route.fulfill({
        json: [{ id, alias, status: 'active', scopes: ['node.read'], expires_at: Date.now() / 1000 + 600 }],
      })
      if (path === '/api/v1/connections/' + id + '/snapshot') {
        requests++
        const now = Date.now()
        return route.fulfill({ headers: { 'Cache-Control': 'no-store' }, json: {
          ...sample, schema_version: 'usdbnode.snapshot.v5', observed_at_ms: now, served_at_ms: now,
          disk: { status: 'available', at_ms: now, counts: {}, truncated: false },
          activity: { source: 'monitor', duration_ms: 123, lifecycle_ms: 100, processes: {} },
        } })
      }
      const filename = path === '/' ? 'index.html' : path.slice(1)
      if (!['index.html', 'console.js', 'index.css', 'usdb.png', 'node.svg'].includes(filename)) return route.abort()
      return route.fulfill({ path: new URL('../web/dist-buckyos/' + filename, import.meta.url).pathname })
    })
    const result = await inspectDesktop(page, {
      origin, app, target, signal: AbortSignal.timeout(60000),
      check() { assert.ok([origin + '/', 'about:blank'].includes(page.url())) },
    })
    assert.deepEqual(result, { refreshes: 2, diskPanel: true })
    assert.equal(requests, 4) // auto-open, explicit readback, two automatic renewals
  } finally {
    await browser.close()
  }
})
