import { renameSync, writeFileSync } from 'node:fs'
import { lstat } from 'node:fs/promises'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { deliver } from './pikg-delivery/cli.mjs'
import { snapshot, unchanged, validateConfig } from './pikg-delivery/package.mjs'
import { password, readJson, runner, sessionFor, temporary } from './pikg-delivery/runtime.mjs'
import { checkTarget, execute, requireCheck } from './workflow.mjs'
import { desktop } from './desktop.mjs'

const [action, ...extra] = process.argv.slice(2)
const abort = new AbortController()
for (const name of ['SIGINT', 'SIGHUP', 'SIGTERM']) process.on(name, () => abort.abort())
const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(10 * 60_000)])
const gateway = () => readJson('/opt/buckyos/etc/node_gateway_info.json')
const state = '.usdbnode'
const pin = join(state, 'target.json')
const digest = /^[a-f0-9]{64}$/
const run = randomUUID()

function receipt(summary) {
  const path = join(state, 'receipt.json')
  const tmp = path + '.' + run
  writeFileSync(tmp, JSON.stringify({ run, at: new Date().toISOString(), ...summary }) + '\n',
    { flag: 'wx', mode: 0o600 })
  renameSync(tmp, path)
}

async function main() {
  if (!action || action === '--help') {
    console.log('deploy-usdbnode check | install | upgrade | verify | receipt')
    return
  }
  requireCheck(extra.length === 0 && process.versions.node.startsWith('24.'), 'USAGE')
  const target = await readJson(pin)
  const { candidate, version, sha256, previous, paired, intent } = target
  requireCheck(['install', 'upgrade'].includes(intent) && ['check', 'verify', intent].includes(action) &&
    /^[a-zA-Z0-9_-]{1,80}$/.test(candidate) && /^\d+\.\d+\.\d+$/.test(version) && digest.test(sha256) &&
    (intent === 'install' ? previous === null : digest.test(previous) && previous !== sha256) &&
    (paired === null || (/^node_[0-9a-f]{32}$/.test(paired?.nodeId) && Number.isSafeInteger(paired?.chainId))),
  'TARGET_INVALID')
  const cfg = validateConfig(await readJson(join(candidate, 'delivery.json')))
  requireCheck(cfg.zone === target.zone && cfg.owner === target.owner &&
    cfg.appDid === 'did:bns:usdbnode.' + cfg.owner && cfg.appType === 'dapp' &&
    isDeepStrictEqual(cfg.subpackages, ['script']) && isDeepStrictEqual(cfg.grant, []), 'DELIVERY_CONFIG')
  const file = join(candidate, 'dapp_dist', 'usdbnode-' + version + '.pikg')
  const lock = join(state, 'attempt-' + sha256)
  let result, scratch, failure, cleaned = false
  try {
    await temporary(async dir => {
      scratch = dir
      const cli = runner(dir, signal)
      const pkg = await snapshot(file, dir, cli, cfg, sha256)
      requireCheck(pkg.app.name === 'usdbnode' && pkg.app.owner === 'did:bns:' + cfg.owner &&
        pkg.app.version === version && pkg.declared.length === 0 && pkg.signer === target.signer &&
        pkg.doc.service_config_tips?.service_endpoints?.www?.expose?.allow_guest === false, 'PACKAGE_MISMATCH')
      const checkSource = async () => checkTarget(await gateway(), cfg, pkg, action === 'verify' ? sha256 : previous)
      const checkLive = async () => checkTarget(await gateway(), cfg, pkg, sha256)
      await checkSource()
      console.log('USDB Node', intent, version, cfg.zone, cfg.owner, pkg.digest,
        pkg.signer ? '作者签名已验证' : '未签名私有包', '权限 0')
      const sdk = await import('/opt/buckyos/libexec/buckyos-tool/dist/node.mjs')
      requireCheck(typeof sdk.VerifyHubClient === 'function', 'SDK_MISSING')
      if (action === 'check') {
        const browser = await desktop(cfg, signal)
        try { await browser.open() }
        finally { requireCheck((await browser.cleanup()).closed, 'BROWSER_CLOSE') }
        console.log('包、实例与 Desktop 登录入口核对通过，未登录或提交。')
        return
      }
      requireCheck(process.stdin.isTTY && process.stderr.isTTY, 'TTY_REQUIRED')
      if (action !== 'verify') {
        try { writeFileSync(lock, run, { mode: 0o600, flag: 'wx' }) }
        catch { requireCheck(false, 'ATTEMPT_EXISTS') }
      }
      let browser
      result = await execute(action, {
        signal, checkSource,
        record(value) {
          result = value
          receipt({ action, version, ...value, tempRemoved: false })
          console.log('USDB Node', value.stage)
        },
        async login() {
          browser = await desktop(cfg, signal)
          await browser.open()
          let first = true
          // Use the same owner's ordinary password once for the fresh Desktop and
          // Control Panel logins. Cookbook independently prompts for each actual write.
          return sessionFor(dir, cfg, async args => {
            if (args.includes('install') && !args.includes('--dry-run')) {
              await checkSource()
              await unchanged(pkg)
              signal.throwIfAborted()
            }
            return cli(args)
          }, signal, sdk, 'password', async (owner, stop) => {
            await checkSource()
            const secret = await password(owner, stop)
            if (first) {
              first = false
              await browser.login(secret)
            }
            return secret
          })
        },
        deliver(io) {
          return deliver(action === 'verify' ? 'status' : action, pkg, cfg, {
            ...io, signal, auth: 'password', planFile: join(dir, 'plan.json'), probe: checkLive,
          })
        },
        async inspect() {
          await checkLive()
          const answer = await browser.inspect(paired)
          await checkLive()
          return answer
        },
        cleanup: () => browser?.cleanup() ?? Promise.resolve({ closed: null, loggedOut: null }),
      })
    })
  } catch (error) {
    failure = error
  } finally {
    if (result) {
      cleaned = await lstat(scratch).then(() => false, e => e.code === 'ENOENT')
      const reason = failure ? safeError(failure) : null
      receipt({ action, version, ...result, reason, tempRemoved: cleaned })
      console.log('普通会话注销', result.loggedOut, 'Desktop 注销', result.desktopLoggedOut,
        '浏览器关闭', result.browserClosed, '临时目录移除', cleaned)
    }
  }
  if (failure) throw failure
  if (result) requireCheck(cleaned && result.stage === 'verified', 'CLEANUP_UNCONFIRMED')
}

function safeError(error) {
  if (signal.aborted || error.message === '密码输入已取消') return 'CANCELLED_OR_TIMEOUT'
  if (error.check) return error.check
  if (error.name === 'TimeoutError') return 'TIMEOUT'
  if (['SUDO_REQUIRED', 'VERSION_REJECTED', 'SESSION_EXPIRED', 'PLAN_STALE',
    'PERMISSION_DENIED', 'PASSWORD_REQUIRED', 'ADMIN_REQUIRED'].includes(error.code)) return error.code
  return 'CHECK_FAILED'
}

main().catch(error => {
  console.error('USDB Node 未完成', safeError(error))
  console.error('请先核对 receipt 和目标实例，勿重复提交。')
  process.exitCode = 1
})
