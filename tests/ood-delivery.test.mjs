import test from 'node:test'
import assert from 'node:assert/strict'
import { checkTarget, checkPlan, execute } from '../deploy/buckyos/workflow.mjs'
import { isAppHome, validateSnapshot } from '../deploy/buckyos/desktop.mjs'

const target = { nodeId: 'node_' + '1'.repeat(32), chainId: 7 }
const plan = { plan: 'UPGRADE', alreadyInstalled: false, permissions: [], newPermissions: [],
  preflight: { state: 'confirmation' } }

test('only the exact app home with an optional Desktop frame nonce is accepted', () => {
  const app = 'https://usdbnode.test.local'
  for (const suffix of ['/', '/#bfp=11223344-5566-7788-99aa-bbccddeeff00'])
    assert.equal(isAppHome(app + suffix, app), true)
  for (const value of ['about:blank', 'bad', 'https://usdbnode.test.local.other/#bfp=1',
    'http://usdbnode.test.local/', 'https://user@usdbnode.test.local/', app + '/login',
    app + '/sso_callback?nonce=1#bfp=abc', app + '/?nonce=1', app + '/#other'])
    assert.equal(isAppHome(value, app), false)
})

test('the gateway must match the pin, instance and target AppDoc', () => {
  const cfg = { zone: 'test.local', owner: 'test' }
  const pkg = { instance: 'usdbnode@test', app: { app_id: 'usdbnode', app_doc_object_id: 'doc' },
    digest: 'sha256:abc' }
  const info = { node_info: { this_zone_host: cfg.zone }, app_info: {} }
  checkTarget(info, cfg, pkg, null)
  const route = { app_id: 'usdbnode', app_instance_id: pkg.instance, app_owner_user_id: 'test',
    deployment: { app_instance_id: pkg.instance, pikg_digest: 'abc', app_doc_object_id: 'doc' } }
  info.app_info.usdbnode = route
  checkTarget(info, cfg, pkg, 'abc')
  assert.throws(() => checkTarget(info, cfg, pkg, null), /ALREADY_INSTALLED/)
  assert.throws(() => checkTarget(info, cfg, pkg, 'other'), /INSTANCE_CHANGED/)
  assert.throws(() => checkTarget(info, { ...cfg, zone: 'other.local' }, pkg, 'abc'), /ZONE_MISMATCH/)
  info.app_info.another = route
  assert.throws(() => checkTarget(info, cfg, pkg, 'abc'), /INSTANCE_CHANGED/)
  delete info.app_info.another
  route.deployment.app_doc_object_id = 'changed'
  assert.throws(() => checkTarget(info, cfg, pkg, 'abc'), /INSTANCE_CHANGED/)
})

test('a change in intent, existing permissions or requested permissions stops submission', () => {
  checkPlan({ ...plan, plan: 'FRESH_INSTALL' }, 'install')
  assert.throws(() => checkPlan(plan, 'install'), /PLAN_CHANGED/)
  for (const item of [{ plan: 'SATISFIED' }, { permissions: ['other'] },
    { newPermissions: ['other'] }, { preflight: { state: 'blocked' } }])
    assert.throws(() => checkPlan({ ...plan, ...item }, 'upgrade'))
})

function simulation() {
  const data = { submits: 0, records: [], closed: 0, cleanup: 0 }
  const io = {
    signal: new AbortController().signal,
    record: value => data.records.push(value),
    async login() {
      return {
        async run() { data.submits++; return { task_id: 'private' } },
        async close() { data.closed++; return true },
      }
    },
    async checkSource() {},
    async deliver({ run, notify }) {
      notify(plan)
      await run(['app', 'install', 'candidate'])
      return { state: 'running', permissions: [] }
    },
    async inspect() { return { refreshes: 2, diskPanel: true } },
    async cleanup() { data.cleanup++; return { closed: true, loggedOut: true } },
  }
  return { data, io }
}

test('one write, separate desktop and cleanup results and no SDK payload in receipt', async () => {
  const { io, data } = simulation()
  const r = await execute('upgrade', io)
  assert.equal(r.stage, 'verified')
  assert.equal(r.refreshes, 2)
  assert.equal(data.submits, 1)
  assert.equal(data.closed, 1)
  assert.equal(data.cleanup, 1)
  assert.doesNotMatch(JSON.stringify(data.records), /private|task_id/)
})

test('cancelled authentication closes browser even if no control session was returned', async () => {
  const { io, data } = simulation()
  io.login = async () => { throw Error('cancel') }
  await assert.rejects(execute('upgrade', io), /cancel/)
  assert.equal(data.submits, 0)
  assert.equal(data.cleanup, 1)
  assert.equal(data.records.at(-1).loggedOut, null)
})

test('a changed source or unreviewed submission cannot write', async () => {
  for (const mode of ['changed', 'unreviewed', 'verify', 'abort']) {
    const { io, data } = simulation()
    if (mode === 'changed') io.checkSource = async () => { throw Error('changed') }
    if (mode === 'unreviewed') io.deliver = async ({ run }) => run(['app', 'install', 'candidate'])
    if (mode === 'abort') io.signal = AbortSignal.abort()
    await assert.rejects(execute(mode === 'verify' ? 'verify' : 'upgrade', io))
    assert.equal(data.submits, 0)
    assert.equal(data.closed, 1)
    assert.equal(data.cleanup, 1)
  }
})

test('unconfirmed write never retries or leaks SDK errors', async () => {
  const { io, data } = simulation()
  io.login = async () => ({
    async run() { data.submits++; throw Error('sensitive response') },
    async close() { throw Error('sensitive response') },
  })
  await assert.rejects(execute('upgrade', io))
  assert.equal(data.submits, 1)
  assert.equal(data.cleanup, 1)
  assert.equal(data.records.at(-1).write, 'unknown')
  assert.equal(data.records.at(-1).loggedOut, false)
  assert.doesNotMatch(JSON.stringify(data.records), /sensitive/)
})

test('a failed UI check preserves successful deployment and attempts logout', async () => {
  const { io, data } = simulation()
  io.inspect = async () => { throw Error('UI') }
  await assert.rejects(execute('upgrade', io), /UI/)
  const r = data.records.at(-1)
  assert.equal(r.running, true)
  assert.equal(r.desktop, false)
  assert.equal(r.loggedOut, true)
  assert.equal(r.browserClosed, true)
})

test('missing logout confirmation never reports clean success', async () => {
  const { io } = simulation()
  io.cleanup = async () => ({ closed: true, loggedOut: false })
  assert.equal((await execute('upgrade', io)).stage, 'cleanup_unconfirmed')
})

test('readback only does not submit and can verify an already installed target', async () => {
  const { io, data } = simulation()
  io.deliver = async () => ({ state: 'running', permissions: [] })
  assert.equal((await execute('verify', io)).stage, 'verified')
  assert.equal(data.submits, 0)
})

test('desktop requires fresh v5 observations from the exact read-only node', () => {
  const d = { node_id: target.nodeId, network: { chain_id: target.chainId }, scopes: ['node.read'],
    schema_version: 'usdbnode.snapshot.v5', disk: { status: 'available' }, state: 'ready',
    activity: { source: 'monitor' }, served_at_ms: 101, observed_at_ms: 100,
    components: Object.fromEntries(['usdb_chain', 'balance_history', 'bitcoin', 'usdb_indexer']
      .map(k => [k, { current: 0 }])) }
  validateSnapshot(d, target)
  for (const other of [{ mining: null }, { scopes: ['node.read', 'mining.read'] }, { node_id: 'other' },
    { network: { chain_id: 8 } }, { disk: { status: 'unavailable' } }, { components: {} },
    { schema_version: 'usdbnode.snapshot.v3' }, { served_at_ms: 120100 }])
    assert.throws(() => validateSnapshot({ ...d, ...other }, target))
})
