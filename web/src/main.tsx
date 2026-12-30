import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { KeyRound, LogOut, RefreshCw, Unplug } from 'lucide-react'
import { forget, hasProof, login, logout, observe, RequestError, type Snapshot } from './api'
import { Overview, tabs, type Tab } from './overview'
import './style.css'

const lan = window.location.hostname !== '127.0.0.1'

const issues: Record<string, string> = {
  OBSERVATION_STALE: '观测已过期。请检查主机采集进程及监控文件的更新时间。',
  OBSERVATION_UNAVAILABLE: '尚未取得有效观测。请确认采集器正在运行，并检查监控是否已启用。',
  INVALID_TIMESTAMP: '采样时间异常。请检查主机时间和时钟同步。',
  BINDING_MISMATCH: '节点配置或网络身份变化。请在主机核对工具包、配置路径和网络，勿覆盖原有数据。',
  UNSUPPORTED_VERSION: '暂不支持此工具或快照版本。请核对管理服务与节点工具版本。',
  GENERATION_CHANGED: '采样期间节点实例或配置发生变化。请等待下一次完整采集。',
  UNSAFE_SOURCE: '状态文件路径、权限或大小不符合要求。请在主机上核查文件所有者与访问权限。',
  INVALID_OBSERVATION: '节点观测格式异常。请核对工具包与采集器版本。',
  KIT_UNAVAILABLE: '无法读取节点工具包。请确认节点安装位置和采集账号。',
  PROBE_TIMEOUT: '节点状态探测超时。请在主机检查 Docker、RPC 和节点工具。',
  PROBE_FAILED: '节点工具未返回可用报告。请在主机运行 usdb-node status --json 核查。',
}

function Login({ onLogin, expired }: { onLogin: () => void; expired: boolean }) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(expired ? '会话已失效，请重新登录。' : '')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const ticket = String(new FormData(form).get('ticket')).trim()
    form.reset()
    setBusy(true)
    try {
      await login(ticket)
      onLogin()
    } catch (error) {
      setMessage(
        error instanceof RequestError && error.code === 'INVALID_TICKET'
          ? '票据无效、已使用或已过期，请重新获取。'
          : '登录失败，请检查管理服务和访问地址。'
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className="login panel">
      <KeyRound size={30} />
      <h1>{lan ? '登录局域网控制台' : '登录本机控制台'}</h1>
      <p>在主机上使用管理服务账号获取一次性票据。</p>
      <pre>usdbnode ticket</pre>
      <form onSubmit={submit}>
        <label htmlFor="ticket">登录票据</label>
        <input
          id="ticket"
          name="ticket"
          required
          type="password"
          autoComplete="off"
          maxLength={128}
          placeholder="粘贴 2 分钟内有效的票据"
        />
        {message && <p role="alert">{message}</p>}
        <button className="primary" disabled={busy}>
          {busy ? '正在登录…' : '查看节点状态'}
        </button>
      </form>
      <small>{lan ? 'HTTP 未加密，仅限可信局域网测试。' : '仅限本机或 SSH 隧道使用。'}请勿输入钱包私钥。</small>
    </main>
  )
}

function Console() {
  const [signedIn, setSignedIn] = useState(hasProof)
  const [expired, setExpired] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [tab, setTab] = useState<Tab>('overview')
  const [data, setData] = useState<Snapshot>()
  const [issue, setIssue] = useState<RequestError>()
  const [busy, setBusy] = useState(false)
  const [hidden, setHidden] = useState(document.hidden)
  const inflight = useRef<AbortController | undefined>(undefined)
  const expiry = useRef<number | undefined>(undefined)

  const clear = useCallback(() => {
    inflight.current?.abort()
    window.clearTimeout(expiry.current)
    setData(undefined)
    setIssue(undefined)
  }, [])
  const refresh = useCallback(async () => {
    inflight.current?.abort()
    const signal = (inflight.current = new AbortController()).signal
    const start = performance.now()
    setBusy(true)
    try {
      const next = await observe(signal)
      if (signal.aborted) return
      const remaining = 120_000 - (next.served_at_ms - next.observed_at_ms) - (performance.now() - start)
      if (remaining <= 0) throw new RequestError('OBSERVATION_STALE')
      window.clearTimeout(expiry.current)
      expiry.current = window.setTimeout(() => {
        setData(undefined)
        setIssue(new RequestError('OBSERVATION_STALE'))
      }, remaining)
      setData(next)
      setIssue(undefined)
    } catch (error) {
      if (signal.aborted) return
      window.clearTimeout(expiry.current)
      setData(undefined)
      if (error instanceof RequestError && error.code === 'LOGIN_REQUIRED') {
        forget()
        setSignedIn(false)
        setExpired(true)
      } else setIssue(error instanceof RequestError ? error : new RequestError('OFFLINE'))
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }, [])
  useEffect(() => {
    if (!signedIn) return
    function visibility() {
      const hide = document.hidden || !document.hasFocus()
      setHidden(hide)
      if (hide) clear()
      else void refresh()
    }
    const interval = window.setInterval(() => {
      if (!document.hidden && document.hasFocus()) void refresh()
    }, 15_000)
    document.addEventListener('visibilitychange', visibility)
    window.addEventListener('focus', visibility)
    window.addEventListener('blur', visibility)
    visibility()
    return () => {
      inflight.current?.abort()
      window.clearTimeout(expiry.current)
      window.clearInterval(interval)
      document.removeEventListener('visibilitychange', visibility)
      window.removeEventListener('focus', visibility)
      window.removeEventListener('blur', visibility)
    }
  }, [signedIn, clear, refresh])

  return (
    <>
      <header>
        <div className="frame">
          <div className="brand">
            <img width="34" height="34" src="/usdb.png" alt="" />
            USDBNode
          </div>
          {signedIn && (
            <nav aria-label="节点管理">
              {(Object.keys(tabs) as Tab[]).map((k) => (
                <button key={k} aria-current={tab === k ? 'page' : undefined} onClick={() => setTab(k)}>
                  {tabs[k]}
                </button>
              ))}
            </nav>
          )}
          <span className="mode">{lan ? '局域网 HTTP · 只读' : '本机 · 只读'}</span>
          {signedIn && (
            <div className="tools">
              <button disabled={busy} onClick={refresh} aria-label="刷新" title="刷新">
                <RefreshCw />
              </button>
              <button
                aria-label="退出登录"
                title="退出登录"
                onClick={async () => {
                  clear()
                  setSigningOut(true)
                  setSignedIn(false)
                  setExpired(false)
                  await logout().catch(() => {})
                  setSigningOut(false)
                }}
              >
                <LogOut />
              </button>
            </div>
          )}
        </div>
      </header>
      {signingOut ? (
        <main className="login panel">正在退出登录…</main>
      ) : !signedIn ? (
        <Login
          expired={expired}
          onLogin={() => {
            setSignedIn(true)
            setTab('overview')
          }}
        />
      ) : (
        <main className="frame">
          {hidden ? (
            <p>已隐藏节点信息，返回页面后重新读取。</p>
          ) : issue ? (
            <section className="panel error" role="alert">
              <Unplug />
              <h1>暂时无法确认节点状态</h1>
              <p>{issues[issue.code] || (lan ? '无法联系管理服务，请检查节点和局域网连接。' : '无法联系本机管理服务，请检查主机或 SSH 隧道。')}</p>
              <small>
                {issue.code} {issue.id && '· ' + issue.id}
              </small>
              <p>页面会自动重试。失去联系不代表节点已停止。</p>
              <button className="primary" disabled={busy} onClick={refresh}>
                重新读取
              </button>
            </section>
          ) : data ? (
            <Overview s={data} tab={tab} navigate={setTab} />
          ) : (
            <p role="status">正在读取本机观测…</p>
          )}
          <footer>
            USDBNode <i>·</i> 每 15 秒读取一次，页面刷新不会触发节点操作
          </footer>
        </main>
      )}
    </>
  )
}

createRoot(document.getElementById('root')!).render(<Console />)
