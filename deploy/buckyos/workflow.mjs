// No credentials, raw SDK errors or business payloads belong in a receipt.
export function requireCheck(ok, code) {
  if (!ok) throw Object.assign(new Error(code), { check: code })
}

export function checkTarget(info, cfg, pkg, digest) {
  requireCheck(info?.node_info?.this_zone_host === cfg.zone, 'ZONE_MISMATCH')
  const routes = Object.entries(info.app_info ?? {}).filter(([, a]) =>
    !a.service_id && a.app_instance_id === pkg.instance)
  const route = info.app_info?.usdbnode
  if (!digest) {
    requireCheck(!route && !routes.length, 'ALREADY_INSTALLED')
    return
  }
  const d = route?.deployment
  requireCheck(routes.length === 1 && routes[0][0] === 'usdbnode' &&
    route.app_owner_user_id === cfg.owner && route.app_id === pkg.app.app_id &&
    d?.app_instance_id === pkg.instance &&
    d.pikg_digest?.replace(/^sha256:/, '') === digest &&
    (pkg.digest !== 'sha256:' + digest || d.app_doc_object_id === pkg.app.app_doc_object_id),
  'INSTANCE_CHANGED')
}

export function checkPlan(plan, intent) {
  requireCheck(plan.plan === (intent === 'upgrade' ? 'UPGRADE' : 'FRESH_INSTALL') &&
    plan.alreadyInstalled === false, 'PLAN_CHANGED')
  requireCheck(plan.permissions?.length === 0 && plan.newPermissions?.length === 0, 'PERMISSION_CHANGE')
  requireCheck(plan.preflight?.state !== 'blocked', 'PREFLIGHT_BLOCKED')
}

// The receipt records uncertainty BEFORE handing control to a potentially mutating call.
// A fresh, explicitly reviewed plan is required after a failed or interrupted run.
export async function execute(intent, io) {
  const result = { stage: 'login', write: 'none', running: false, desktop: false,
    loggedOut: null, browserClosed: null, desktopLoggedOut: null }
  const save = (stage) => {
    result.stage = stage
    io.record({ ...result })
  }
  let session, failure
  try {
    save('login')
    session = await io.login()
    save(intent === 'verify' ? 'readback' : 'preflight')
    let approved = false
    const answer = await io.deliver({
      notify(plan) {
        if (plan.submitted) return
        checkPlan(plan, intent)
        approved = true
      },
      async run(args, input) {
        io.signal.throwIfAborted()
        if (args[0] !== 'app' || args[1] !== 'install' || args.includes('--dry-run')) {
          return session.run(args, input)
        }
        requireCheck(approved && intent !== 'verify' && result.write === 'none', 'SUBMIT_DENIED')
        await io.checkSource()
        result.write = 'unknown'
        save('confirmation')
        const reply = await session.run(args, input)
        result.write = 'submitted'
        save('readback')
        return reply
      },
    })
    requireCheck(answer.state === 'running' && answer.permissions?.length === 0, 'READBACK_FAILED')
    result.running = true
    save('desktop')
    const checks = await io.inspect()
    result.desktop = true
    result.refreshes = checks.refreshes
    result.diskPanel = checks.diskPanel
  } catch (error) {
    failure = error
    result.failedAt = result.stage
  } finally {
    // Cleanup runs independently of an expired deadline or a cancelled password prompt.
    if (session) result.loggedOut = await session.close().catch(() => false) === true
    const cleanup = await io.cleanup().catch(() => ({ closed: false, loggedOut: false }))
    result.browserClosed = cleanup.closed
    result.desktopLoggedOut = cleanup.loggedOut
    const clean = result.loggedOut === true && cleanup.closed === true && cleanup.loggedOut === true
    save(failure ? 'failed' : clean ? 'verified' : 'cleanup_unconfirmed')
  }
  if (failure) throw failure
  return result
}
