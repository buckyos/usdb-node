import { setTimeout as delay } from 'node:timers/promises'
import { requireCheck } from './workflow.mjs'

export function validateSnapshot(data, target) {
  requireCheck(data?.node_id === target.nodeId && data.network?.chain_id === target.chainId &&
    data.scopes?.length === 1 && data.scopes[0] === 'node.read' && !('mining' in data),
  'BINDING_MISMATCH')
  const age = data.served_at_ms - data.observed_at_ms
  requireCheck(['usdbnode.snapshot.v5', 'usdbnode.snapshot.v6'].includes(data.schema_version) && data.activity?.source === 'monitor' &&
    age >= 0 && age < 120000 && data.state === 'ready' && data.disk?.status === 'available' &&
    ['bitcoin', 'balance_history', 'usdb_indexer', 'usdb_chain'].every(
      name => Number.isSafeInteger(data.components?.[name]?.current)), 'OBSERVATION_UNAVAILABLE')
}

// Only the new, in-memory browser context is used. No user profile or command mailbox.
export async function desktop(cfg, signal) {
  const { chromium } = await import('/opt/buckyos/tools/store/ext-core/playwright/node_modules/playwright-core/index.mjs')
  const sdk = await import('/opt/buckyos/libexec/buckyos-tool/dist/node.mjs')
  const origin = 'https://' + cfg.zone, app = 'https://usdbnode.' + cfg.zone
  const browser = await chromium.launch({
    executablePath: '/opt/buckyos/tools/bin/chromium',
    args: ['--host-resolver-rules=MAP ' + cfg.zone + ' 127.0.0.1,MAP *.' + cfg.zone + ' 127.0.0.1',
      '--no-proxy-server'],
    handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false,
  })
  let page, attempted = false
  const check = () => {
    signal.throwIfAborted()
    requireCheck(new URL(page.url()).origin === origin, 'DESKTOP_ORIGIN')
  }
  return {
    async open() {
      page = await browser.newPage({ viewport: { width: 1440, height: 940 }, serviceWorkers: 'block' })
      page.setDefaultTimeout(15000)
      await page.route('**/*', route => {
        const url = new URL(route.request().url())
        return [origin, app].includes(url.origin) ? route.continue() : route.abort()
      })
      await page.goto(origin + '/')
      await page.locator('#login-password[type=password]').waitFor()
      check()
    },
    async login(secret) {
      check()
      attempted = true
      await page.locator('input[autocomplete=username]').fill(cfg.owner)
      check()
      await page.locator('#login-password[type=password]').fill(secret)
      check()
      await page.getByRole('button', { name: 'Sign In', exact: true }).click()
      await page.getByTestId('desktop-taskbar').waitFor({ state: 'attached', timeout: 35000 })
      check()
    },
    inspect: target => inspectDesktop(page, { origin, app, target, check, signal }),
    async cleanup() {
      let loggedOut = null, closed = false
      try {
        if (attempted) {
          const cookies = await page.context().cookies([origin, app])
          const tokens = new Set(cookies.filter(c => c.name === 'buckyos_refresh_token' &&
            [cfg.zone, 'usdbnode.' + cfg.zone].includes(c.domain.replace(/^\./, ''))).map(c => c.value))
          const hub = new sdk.buckyos.kRPCClient('http://127.0.0.1:3180/kapi/verify-hub', null, null, {
            fetcher: (url, init) => fetch(url, { ...init, redirect: 'error', signal: AbortSignal.timeout(8000) }),
          })
          loggedOut = tokens.size > 0
          for (const refresh_token of tokens) {
            const ok = await hub.call('logout', { refresh_token }).catch(() => false)
            if (ok !== true) loggedOut = false
          }
        }
      } catch { loggedOut = false }
      finally { closed = await browser.close().then(() => true, () => false) }
      return { loggedOut, closed }
    },
  }
}

// Desktop appends a per-window #bfp fragment. Never treat the SSO callback
// or a frame from another origin as the signed-in application.
export function isAppHome(value, app) {
  if (!URL.canParse(value)) return false
  const url = new URL(value)
  return url.origin === app && url.pathname === '/' && !url.username && !url.password &&
    !url.search && (!url.hash || /^#bfp=[A-Za-z0-9_-]+$/.test(url.hash))
}

export async function inspectDesktop(page, { origin, app, target, check, signal }) {
  check()
  await page.goto(origin + '/', { waitUntil: 'domcontentloaded' })
  const bar = page.getByTestId('desktop-taskbar')
  await bar.waitFor({ state: 'attached', timeout: 30000 })
  if (await bar.getAttribute('aria-hidden') === 'true') await page.getByTestId('desktop-taskbar-avatar').click()
  await page.getByTestId('taskbar-all-apps').click()
  await page.locator('[data-testid^="all-apps-item-usdbnode"]').click()
  const frame = () => page.mainFrame().childFrames().find(f => isAppHome(f.url(), app))
  for (let n = 0; n < 150 && !frame(); n++) await delay(200, null, { signal })
  const f = frame()
  check()
  requireCheck(f, 'APP_FRAME')
  // Older packages land on the list. Newer ones can open a different
  // default node first. Resolve the reviewed binding before taking evidence.
  await f.locator('.connection,.empty,.getting-started,.hero,.observation[role=alert],.pair').first().waitFor()
  if (!target) return { refreshes: 0, diskPanel: null }
  const settings = f.getByRole('button', { name: '节点设置', exact: true })
  if (await settings.isVisible()) await settings.click()
  const row = f.locator('button.connection').filter({ hasText: '已配对' })
    .filter({ hasText: target.nodeId.slice(-8) })
  const response = () => page.waitForResponse(r =>
    r.frame() === f && new URL(r.url()).origin === app &&
    /^\/api\/v1\/connections\/[a-f0-9]+\/snapshot$/.test(new URL(r.url()).pathname),
  { timeout: 25000 })
  async function validate(r) {
    requireCheck(r.status() === 200 && r.headers()['cache-control']?.includes('no-store'), 'SNAPSHOT_HTTP')
    validateSnapshot(await r.json(), target)
  }
  const current = await row.getAttribute('aria-current') === 'true'
  if (current) await row.click()
  const [first] = await Promise.all([response(), current
    ? f.getByRole('button', { name: '刷新', exact: true }).click()
    : row.click()])
  await validate(first)
  await f.locator('.hero').waitFor()
  const tab = name => f.getByRole('button', { name, exact: true }).click()
  await tab('维护')
  await f.getByRole('region', { name: '磁盘与文件系统' }).waitFor()
  await tab('挖矿')
  await f.getByText(/未开启挖矿状态读取权限/).waitFor()
  await tab('概览')
  await f.locator('.hero').waitFor()
  await f.evaluate(() => {
    const hero = document.querySelector('.hero')
    window.lostOverview = false
    new MutationObserver(() => {
      if (!hero.isConnected || document.querySelector('.binding,.connection'))
        window.lostOverview = true
    }).observe(document.body, { childList: true, subtree: true })
  })
  for (let i = 0; i < 2; i++) {
    check()
    await validate(await response())
    requireCheck(await f.evaluate(() => !window.lostOverview), 'REFRESH_INTERRUPTED')
  }
  return { refreshes: 2, diskPanel: true }
}
