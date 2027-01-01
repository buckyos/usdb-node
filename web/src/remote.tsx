import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Clock3,
  Fingerprint,
  Plus,
  RefreshCw,
  Server,
  Settings,
  ShieldCheck,
  X,
} from 'lucide-react'
import { Command, inviteCommand, Onboarding } from './onboarding'
import { forget, request, RequestError, type Snapshot } from './api'
import { date, Overview, tabs, type Tab } from './overview'
import './style.css'
import './remote.css'

type Preview = Pick<Snapshot, 'network' | 'node_id' | 'scopes'> & { ca_sha256: string; deadline: number }
type Connection = {
  id: string
  transport?: 'http'
  alias: string
  claim_id: string
  status: keyof typeof stages
  scopes: string[]
  deadline: number
  interval: number
  fingerprint: string
  key_sha256: string
  expires_at: number
  last_contact?: number
}
// Start revalidation while the previous read is still valid. Neither a slow
// request nor repeated clicks may extend its independent display deadline.
const displayLimit = 15_000
const refreshLead = 3_000
const snapshotLifetime = 120_000
const stages = {
  locked: '需要登录票据',
  pending: '等待节点批准',
  approved: '正在验证连接',
  active: '已配对',
  cancelled: '已取消',
  denied: '节点已拒绝',
  expired: '授权已到期',
  revoked: '授权已撤销',
}
const issues: Record<string, string> = {
  INVALID_TICKET: '票据无效、已使用或已过期，请在节点重新获取。',
  LAN_LOGIN_REQUIRED: '节点会话已结束，请在节点重新获取票据。',
  ALREADY_CONNECTED: '节点已连接，请刷新查看。',
  INVALID_OBSERVATION: '无法验证节点返回的状态，已停止展示。',
  NODE_REFUSED: '节点拒绝了本次请求，请检查节点服务和局域网配置。',
  LOGIN_REQUIRED: '请从 BuckyOS 桌面重新登录后打开应用。',
  OWNER_REQUIRED: '此应用仅对实例所有者开放。',
  AUTH_UNAVAILABLE: '暂时无法向 BuckyOS 核验身份，已隐藏节点信息。',
  PROOF_REQUIRED: '会话已更新，请重新打开应用。',
  INVALID_REQUEST: '邀请格式不正确，请粘贴完整 JSON。',
  ENDPOINT_DENIED: '此端点未登记，请联系 OOD 管理员核对私网地址和端口。',
  INVITATION_EXPIRED: '邀请已过期，请在节点重新生成。',
  PAIRING_UNAVAILABLE: '邀请已被使用或失效，请在节点检查配对申请。',
  GRANT_INVALID: '授权已失效，请检查节点授权记录或重新配对。',
  BINDING_MISMATCH: '节点或网络身份发生变化，已停止展示。请在节点核对。',
  TLS_FAILED: '节点证书验证失败，请核对私网端点、证书及系统时间。',
  CA_MISMATCH: '节点证书与指纹不符，已阻止连接。',
  OBSERVATION_UNAVAILABLE: '暂时没有可用观测，请检查采集器。',
  PROBE_TIMEOUT: '节点状态采集超时，暂时无法读取进度。请检查主机上的 Docker 和 RPC 响应时间。',
  UNSUPPORTED_VERSION:
    '节点没有返回可识别的快照。旧版配对服务也可能在采集超时时返回此错误，请先检查采集器日志，再核对版本。',
  OBSERVATION_STALE: '节点观测已过期。请检查采集器。',
  NODE_OFFLINE: '无法连接节点，请检查 OOD 到节点的私网路由。',
  RATE_LIMITED: '查询过于频繁，请稍后重试。',
}
const post = (data: unknown) => ({ method: 'POST', body: JSON.stringify(data) })
const message = (e: unknown) =>
  e instanceof RequestError ? issues[e.code] || '请求失败 · ' + e.code : '请求未完成，请检查网络后重试。'
const waiting = (c: Connection) => ['pending', 'approved'].includes(c.status)

function Pair({ done, fail }: { done: (id: string) => void; fail: (e: unknown) => void }) {
  const [text, input] = useState('')
  const [preview, show] = useState<Preview>()
  const [mining, allow] = useState(false)
  const [busy, working] = useState(false)
  const [checked, check] = useState(false)
  const valid = useRef(true)
  useEffect(
    () => () => {
      valid.current = false
    },
    []
  )
  useEffect(() => {
    if (!preview) return
    const expiry = window.setTimeout(() => {
      input('')
      show(undefined)
      check(false)
      allow(false)
      fail(new RequestError('INVITATION_EXPIRED'))
    }, Math.max(0, preview.deadline * 1000 - Date.now()))
    return () => clearTimeout(expiry)
  }, [preview, fail])
  async function submit() {
    working(true)
    try {
      const invitation = JSON.parse(text)
      if (!preview) {
        show(await request<Preview>('pairings/preview', post({ invitation })))
      } else {
        const scopes = mining ? ['node.read', 'mining.read'] : ['node.read']
        const result = await request<Connection>(
          'pairings',
          post({ invitation, scopes, ca_sha256: preview.ca_sha256 })
        )
        input('')
        if (valid.current) done(result.id)
      }
    } catch (e) {
      if (valid.current) fail(e instanceof SyntaxError ? new RequestError('INVALID_REQUEST') : e)
    } finally {
      working(false)
    }
  }
  return (
    <section className="pair panel">
      <small>接入已有节点　/　{preview ? '02 核对身份' : '01 导入邀请'}</small>
      {preview ? (
        <>
          <h1>核对节点身份</h1>
          <p>在节点终端运行以下命令，独立核对完整 CA 指纹与网络信息。提交后仍需在节点批准。</p>
          <code className="command">sudo -u usdbnode-pair usdbnode-pair identity</code>
          <dl>
            <div>
              <dt>网络</dt>
              <dd>
                {preview.network.bundle} · Chain ID {preview.network.chain_id}
              </dd>
            </div>
            <div>
              <dt>节点 ID</dt>
              <dd>{preview.node_id}</dd>
            </div>
            <div>
              <dt>创世块</dt>
              <dd>
                <code>{preview.network.genesis_hash}</code>
              </dd>
            </div>
            <div>
              <dt>CA · SHA-256</dt>
              <dd>
                <code>{preview.ca_sha256}</code>
              </dd>
            </div>
          </dl>
          <p>只读范围包括节点状态、组件与同步进度。授权最长 30 天。</p>
          {preview.scopes.includes('mining.read') && (
            <label>
              <input type="checkbox" checked={mining} onChange={(e) => allow(e.target.checked)} />
              额外读取挖矿状态
            </label>
          )}
          <label>
            <input type="checkbox" checked={checked} onChange={(e) => check(e.target.checked)} />
            已在节点核对 CA 指纹及网络
          </label>
        </>
      ) : (
        <>
          <h1>连接 USDB 节点</h1>
          <p>在已启用配对服务的节点终端生成一次性邀请。邀请 5 分钟内有效，仅可使用一次。</p>
          <Command text={inviteCommand} />
          <label htmlFor="invite">邀请内容</label>
          <textarea
            id="invite"
            autoComplete="off"
            spellCheck={false}
            placeholder="粘贴终端输出的完整 JSON"
            value={text}
            onChange={(e) => input(e.target.value)}
          />
          <p>请勿输入钱包私钥、密码或助记词。此应用只读取节点状态。</p>
        </>
      )}
      <button className="primary" disabled={busy || !text.trim() || (!!preview && !checked)} onClick={submit}>
        <Fingerprint size={17} />
        {busy ? '正在处理…' : preview ? '提交配对申请' : '核对邀请'}
      </button>
    </section>
  )
}

function Ticket({ origin, done }: { origin: string; done: () => void }) {
  const [busy, working] = useState(false)
  const [error, report] = useState('')
  const address = new URL(origin)
  const local = address.hostname === '127.0.0.1'
  return (
    <form
      className="panel pair"
      onSubmit={async (event) => {
        event.preventDefault()
        if (busy) return
        const form = event.currentTarget
        const ticket = String(new FormData(form).get('ticket')).trim()
        form.reset()
        working(true)
        report('')
        try {
          await request('connections/lan/login', post({ ticket }))
          if (form.isConnected) done()
        } catch (e) {
          report(message(e))
        } finally {
          working(false)
        }
      }}
    >
      <small>HTTP · 只读　/　{origin}</small>
      <h1>登录{local ? '本机' : '局域网'}节点</h1>
      <p>在节点终端以 usdb 身份执行以下命令。票据在 2 分钟内有效，仅可使用一次。</p>
      <code className="command">usdbnode ticket</code>
      <label htmlFor="ticket">一次性登录票据</label>
      <input id="ticket" type="password" autoComplete="off" name="ticket" required maxLength={128} />
      <p>从 OOD 到节点的 HTTP 连接未加密，仅限可信网络测试。请勿输入密码或钱包私钥。</p>
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      <button className="primary" disabled={busy}>
        {busy ? '正在登录…' : '查看节点状态'}
      </button>
    </form>
  )
}

function ObservationStatus({
  row,
  tab,
  issue,
  retry,
}: {
  row: Connection
  tab: Tab
  issue: string
  retry: () => void
}) {
  return (
    <>
      <div className="context">
        <h1>{tabs[tab]}</h1>
        <span>{row.alias}</span>
      </div>
      <section className="panel observation" role={issue ? 'alert' : 'status'}>
        <h2>
          {issue ? <CircleAlert /> : <Clock3 />}
          {issue ? '暂时无法读取节点状态' : '正在读取节点状态…'}
        </h2>
        {issue && (
          <>
            <p>{issue}</p>
            <small>
              {row.last_contact && <>上次联系 {date(row.last_contact * 1000)} · </>}
              将自动重试
            </small>
            <button onClick={retry} className="primary">
              立即重试
            </button>
          </>
        )}
      </section>
    </>
  )
}

// Only an opaque connection ID is a preference. The authenticated list is
// authoritative, including when a different owner uses the same browser.
const preference = 'usdbnode.default'
function initialConnection(rows: Connection[]) {
  const paired = rows.filter((c) => c.status === 'active' && !c.transport)
  let saved: string | null = null
  try {
    saved = localStorage.getItem(preference)
  } catch {
    /* Third-party storage may be blocked in an iframe. */
  }
  return (
    paired.find((c) => c.id === saved) ??
    paired.sort((a, b) => (b.last_contact ?? 0) - (a.last_contact ?? 0))[0] ??
    rows.find((c) => c.status === 'active') ??
    rows.find(waiting)
  )
}

function NodeSettings({
  rows,
  current,
  change,
  dismiss,
  remove,
  signOut,
}: {
  rows: Connection[]
  current?: Connection
  change: (id: string) => void
  dismiss: () => void
  remove: (mode: 'forget' | 'revoke') => Promise<void>
  signOut: () => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [confirm, ask] = useState<'forget' | 'revoke'>()
  const [busy, working] = useState(false)
  useEffect(() => {
    const panel = dialog.current!
    panel.showModal()
    return () => panel.close()
  }, [])
  const active = current?.status === 'active'
  return (
    <dialog
      className="node-settings"
      ref={dialog}
      aria-labelledby="settings-title"
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) dismiss()
      }}
      onClick={(e) => {
        if (e.target === dialog.current && e.clientX < e.currentTarget.getBoundingClientRect().left && !busy)
          dismiss()
      }}
    >
      <div className="context">
        <h2 id="settings-title">节点设置</h2>
        <button aria-label="关闭设置" disabled={busy} onClick={dismiss}>
          <X size={19} />
        </button>
      </div>
      <div className="settings-heading">
        <h3>我的节点</h3>
        <button disabled={busy} onClick={() => change('add')}>
          <Plus size={16} />
          添加节点
        </button>
      </div>
      {!rows.length && <p>还没有绑定节点。添加后，打开应用将直接进入概览。</p>}
      {rows.map((row) => (
        <button
          className="connection"
          key={row.id}
          disabled={busy}
          aria-current={current?.id === row.id ? 'true' : undefined}
          onClick={() => (current?.id === row.id ? dismiss() : change(row.id))}
        >
          <Server size={18} />
          <span>
            {row.alias}
            <small>{row.transport && row.status === 'active' ? '临时会话' : stages[row.status]}</small>
          </span>
          {current?.id === row.id ? <Check size={18} /> : <ChevronRight size={17} />}
        </button>
      ))}
      {rows.some((row) => row.status === 'active' && !row.transport) && (
        <small>下次打开时，优先显示上次查看的已配对节点。</small>
      )}
      {current && (
        <section className="binding">
          <h2>
            <ShieldCheck />
            {current.transport ? '临时只读连接' : '连接授权'}
          </h2>
          <strong>{current.alias}</strong>
          <p>
            {current.transport ? 'HTTP 未加密' : stages[current.status]}
            {active && <> · 到期 {date(current.expires_at * 1000)}</>}
          </p>
          {!!current.last_contact && <p>最近联系 {date(current.last_contact * 1000)}</p>}
          {current.transport ? (
            active && (
              <button
                disabled={busy}
                onClick={() => {
                  working(true)
                  void signOut()
                }}
              >
                退出 HTTP 节点
              </button>
            )
          ) : confirm ? (
            <>
              <p>
                {confirm === 'revoke'
                  ? '撤销后，本实例将无法再读取此节点。'
                  : '只会删除 App 内的密钥和记录。节点端可能仍有授权，请另行撤销。'}
              </p>
              <div className="tools">
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => {
                    working(true)
                    void remove(confirm)
                  }}
                >
                  确认{confirm === 'revoke' ? '撤销' : '移除'}
                </button>
                <button disabled={busy} onClick={() => ask(undefined)}>
                  取消
                </button>
              </div>
            </>
          ) : (
            <div className="tools">
              {(active || current.status === 'approved') && (
                <button onClick={() => ask('revoke')}>撤销并断开</button>
              )}
              <button onClick={() => ask('forget')}>仅从本地移除</button>
            </div>
          )}
        </section>
      )}
    </dialog>
  )
}

function Console() {
  const [list, setList] = useState<Connection[]>()
  const [defaultId, setDefaultId] = useState('')
  const [data, show] = useState<Snapshot>()
  const [issue, alert] = useState('')
  const [note, inform] = useState('')
  const [settings, openSettings] = useState(false)
  const [tab, navigate] = useState<Tab>('overview')
  const [view, setView] = useState({ id: '' })
  const generation = useRef(0)
  const refresh = useRef<() => void>(() => {})
  const selected = view.id || defaultId
  const current = list?.find((c) => c.id === selected)
  function change(id: string) {
    generation.current++
    show(undefined)
    alert('')
    inform('')
    openSettings(false)
    navigate('overview')
    if (!id || (id !== 'new' && id !== 'add' && !list?.some((row) => row.id === id))) setList(undefined)
    setDefaultId('')
    setView({ id })
  }
  useEffect(() => {
    // Resolve the default from the first authenticated list in this view.
    // A renewal must never silently switch an open dashboard to a different node.
    let target = view.id
    let remembered = false
    const id = ++generation.current
    let timer = 0,
      expiry = 0
    let loading = false
    function clearRead() {
      clearTimeout(expiry)
      show(undefined)
    }
    async function load() {
      if (document.hidden || loading || id !== generation.current) return
      loading = true
      clearTimeout(timer)
      const start = Date.now()
      const startedAt = performance.now()
      let poll = displayLimit
      let waitingForApproval = false
      let readingSnapshot = false
      try {
        const session = await request<{ proof: string; expires_in: number }>('session')
        if (id !== generation.current) return
        if (sessionStorage.getItem('usdbnode.proof') !== session.proof) {
          openSettings(false)
          clearRead()
          setList(undefined)
        }
        sessionStorage.setItem('usdbnode.proof', session.proof)
        const rows = await request<Connection[]>('connections')
        if (id !== generation.current) return
        if (!target) {
          target = initialConnection(rows)?.id ?? ''
          setDefaultId(target)
        }
        setList(rows)
        const row = rows.find((c) => c.id === target)
        if (row?.status !== 'active') clearRead()
        if (row && waiting(row)) {
          waitingForApproval = true
          poll = row.interval * 1000
          const progress = await request<Connection>('pairings/' + row.id)
          if (id !== generation.current) return
          setList(rows.map((c) => (c.id === row.id ? progress : c)))
          if (progress.status === 'active') {
            setView({ id: row.id })
            return
          }
        } else if (row?.status === 'active') {
          readingSnapshot = true
          const value = await request<Snapshot>('connections/' + row.id + '/snapshot')
          if (id !== generation.current) return
          const lifetime = Math.min(
            displayLimit,
            session.expires_in * 1000,
            row.expires_at * 1000 - start,
            snapshotLifetime - (value.served_at_ms - value.observed_at_ms)
          )
          const remaining = lifetime - Math.max(performance.now() - startedAt, Date.now() - start)
          if (remaining <= 0) throw new RequestError('OBSERVATION_STALE')
          // Avoid a tight retry loop as a single sample approaches its age limit.
          poll = Math.max(5_000, lifetime - refreshLead)
          if (!row.transport && !remembered) {
            remembered = true
            try {
              if (localStorage.getItem(preference) !== row.id) localStorage.setItem(preference, row.id)
            } catch {
              /* Optional preference. Reading is independent of persistence. */
            }
          }
          show(value)
          clearTimeout(expiry)
          expiry = window.setTimeout(() => {
            if (id === generation.current) show(undefined)
          }, remaining)
        }
        // A successful list request alone does not mean the snapshot recovered.
        if (target !== 'new') alert('')
      } catch (error) {
        if (id !== generation.current) return
        clearRead()
        if (
          !(error instanceof RequestError) ||
          [
            'LOGIN_REQUIRED',
            'OWNER_REQUIRED',
            'AUTH_UNAVAILABLE',
            'PROOF_REQUIRED',
            'HOST_DENIED',
            'ORIGIN_DENIED',
            'SERVICE_UNAVAILABLE',
          ].includes(error.code)
        ) {
          forget()
          setList(undefined)
          openSettings(false)
        } else if (readingSnapshot && ['GRANT_INVALID', 'LAN_LOGIN_REQUIRED'].includes(error.code)) {
          const status = error.code === 'LAN_LOGIN_REQUIRED' ? 'locked' : 'revoked'
          setList((rows) => rows?.map((row) => (row.id === target ? { ...row, status } : row)))
          openSettings(false)
        }
        alert(message(error))
      } finally {
        loading = false
      }
      if (id === generation.current && !document.hidden)
        timer = window.setTimeout(
          load,
          waitingForApproval ? poll : Math.max(1000, startedAt + poll - performance.now())
        )
    }
    function visibility() {
      if (document.hidden) clearTimeout(timer)
      else void load()
    }
    refresh.current = load
    document.addEventListener('visibilitychange', visibility)
    void load()
    return () => {
      document.removeEventListener('visibilitychange', visibility)
      generation.current++
      refresh.current = () => {}
      clearTimeout(timer)
      clearTimeout(expiry)
    }
  }, [view])

  async function signOut() {
    const id = ++generation.current
    show(undefined)
    try {
      const result = await request<{ status: string }>('connections/lan/logout', post({}))
      if (id !== generation.current) return
      change('')
      inform(result.status === 'signed_out' ? '已退出 HTTP 节点。' : '已清除本次连接，节点端会话注销未确认。')
    } catch (e) {
      if (id === generation.current) {
        change('')
        inform('未确认退出。' + message(e))
      }
    }
  }

  async function remove(confirm: 'forget' | 'revoke') {
    if (!current) return
    const id = ++generation.current
    show(undefined)
    try {
      const reply = await request<{ status: string }>(
        'connections/' + current.id + '/disconnect',
        post({ mode: confirm })
      )
      if (id !== generation.current) return
      change('')
      inform(
        reply.status === 'revoked'
          ? '节点已确认撤销，本地密钥已删除。'
          : '仅删除了本地绑定。请在节点终端检查并撤销剩余授权。'
      )
    } catch (e) {
      if (id === generation.current) {
        setList(undefined)
        inform(message(e) + ' 未确认撤销，请核查节点授权。')
        openSettings(false)
        setView({ id: current.id })
      }
    }
  }
  const paired = current?.status === 'active'
  const http = list?.find((row) => row.transport === 'http')
  const adding = selected === 'new' || selected === 'add'
  const canReturn =
    selected === 'add'
      ? list?.some((c) => c.status === 'active' || waiting(c))
      : selected === 'new' || (current && !paired)
  return (
    <>
      <header>
        <div className="frame">
          <div className="brand">
            <img width="34" height="34" src="/usdb.png" alt="" />
            USDB Node
          </div>
          {paired && (
            <nav aria-label="节点管理">
              {(Object.keys(tabs) as Tab[]).map((t) => (
                <button key={t} aria-current={tab === t ? 'page' : undefined} onClick={() => navigate(t)}>
                  {tabs[t]}
                </button>
              ))}
            </nav>
          )}
          <span className="mode">{current?.transport === 'http' ? 'HTTP' : 'BuckyOS'} · 只读</span>
          <div className="tools">
            <button aria-label="刷新" onClick={() => refresh.current()}>
              <RefreshCw />
            </button>
            <button
              aria-label="节点设置"
              title="节点设置"
              aria-haspopup="dialog"
              disabled={!list}
              onClick={() => openSettings(true)}
            >
              <Settings />
            </button>
          </div>
        </div>
      </header>
      <main className="frame remote">
        {settings && list && (
          <NodeSettings
            key={current?.id + '/' + current?.status}
            rows={list}
            current={current}
            change={change}
            dismiss={() => openSettings(false)}
            remove={remove}
            signOut={signOut}
          />
        )}
        {list && canReturn && (
          <button className="back" onClick={() => change(selected === 'add' ? '' : 'add')}>
            <ChevronLeft size={16} />
            {selected === 'add' ? '返回节点' : '返回接入指引'}
          </button>
        )}
        {issue && !paired && (
          <p role="alert" className="notice">
            {issue}
          </p>
        )}
        {note && <p role="status">{note}</p>}
        {!list ? (
          !issue && <p>正在验证 BuckyOS 会话…</p>
        ) : selected === 'new' ? (
          <Pair done={change} fail={(e) => alert(message(e))} />
        ) : !current ? (
          <>
            {selected && !adding && <p role="status">原连接已移除，请在节点设置中选择其他节点。</p>}
            <Onboarding connect={() => change('new')} http={http ? () => change(http.id) : undefined} />
          </>
        ) : current.transport === 'http' && !paired ? (
          <Ticket origin={current.alias} done={() => change(current.id)} />
        ) : paired ? (
          data ? (
            <Overview remote s={data} tab={tab} navigate={navigate} />
          ) : (
            <ObservationStatus row={current} tab={tab} issue={issue} retry={() => refresh.current()} />
          )
        ) : (
          <section className="panel pair">
            <small>{current.alias}</small>
            <h1>{stages[current.status]}</h1>
            {waiting(current) && (
              <>
                <p>
                  在节点运行 <code>sudo -u usdbnode-pair usdbnode-pair list</code>
                  。核对用户、实例、只读范围和下方完整请求指纹，确认一致后在节点批准。
                </p>
                <dl>
                  <div>
                    <dt>请求指纹</dt>
                    <dd>
                      <code>{current.fingerprint}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>客户端公钥</dt>
                    <dd>
                      <code>{current.key_sha256}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>只读范围</dt>
                    <dd>{current.scopes.join(' · ')}</dd>
                  </div>
                </dl>
                <code className="command">
                  sudo -u usdbnode-pair usdbnode-pair approve {current.claim_id} {current.fingerprint}
                </code>
                <p>
                  领取期限 {date(current.deadline * 1000)} · 每 {current.interval} 秒自动检查
                </p>
              </>
            )}
          </section>
        )}
        <footer>USDB Node　·　只读连接，查看状态不会触发节点操作</footer>
      </main>
    </>
  )
}
createRoot(document.getElementById('root')!).render(<Console />)
