import { Activity, ChevronDown, Server } from 'lucide-react'
import type { ActivityReport, Service, Snapshot } from './api'

const stages: Record<string, string> = {
  starting: '正在初始化',
  loading_block_index: '加载区块索引',
  loading_wallet: '加载钱包',
  validating_snapshot: '验证 UTXO 快照',
  reinitializing_chainstate: '重新加载链状态',
  verifying_blocks: '校验近期区块',
  downloading: '下载快照',
  download_retry: '等待续传',
  verifying_file: '校验快照文件',
  waiting_for_core: '等待 Bitcoin Core 启动',
  waiting_for_headers: '等待基准区块头',
  waiting_for_rpc: '等待 Core RPC',
  core_reading: '读取 UTXO',
  core_flushing_cache: '写入 UTXO 缓存',
  core_flushing: '写入链状态',
  core_loading: '载入快照',
  core_verifying: '校验 UTXO 哈希',
  core_activating: '确认快照激活',
  file_verified: '文件已校验，等待激活',
  file_published: '快照文件已就绪',
  importing: '导入 UTXO',
  verifying: '验证创世基线',
  replaying: '回放历史区块',
  waiting_for_blocks: '等待上游区块',
}
const runtime = {
  running: '运行中', created: '已创建', restarting: '重启中', exited: '已退出',
  dead: '已终止', paused: '已暂停', removing: '移除中',
}
const health = { starting: '启动中', healthy: '健康', unhealthy: '不健康' }
const origin = { monitor: '节点监控', inline: '本轮检查', cli: '进度命令' }
const timeout = {
  lifecycle: '生命周期检查超时', progress: '进度查询超时', monitor: '节点监控超时',
  budget: '状态检查超时', bitcoin: 'Bitcoin 采样超时',
}
const outcome = { ok: '已返回', timeout: '超时', not_ready: '未就绪', failed: '未通过' }
const format = (n: number) => n.toLocaleString('en-US')
const duration = (ms: number) => ms < 1000 ? ms + ' ms' : (ms / 1000).toFixed(2) + ' 秒'
const elapsed = (n: number) => n < 60 ? n + ' 秒' : n < 3600 ? Math.floor(n / 60) + ' 分钟'
  : Math.floor(n / 3600) + ' 小时 ' + Math.floor(n % 3600 / 60) + ' 分钟'

function Measurement({ label, probe }: { label: string; probe?: ActivityReport['lifecycle_probe'] }) {
  if (!probe) return null
  return (
    <div className="measurement">
      <span>{label}</span>
      <strong className={probe.outcome === 'timeout' ? 'late' : ''}>
        {outcome[probe.outcome]} · {duration(probe.duration_ms)}
      </strong>
      {probe.method && probe.method_ms != null && <small>最慢调用　{probe.method} · {duration(probe.method_ms)}</small>}
    </div>
  )
}

function Job({ label, description, current, target, unit }: {
  label: string; description: string; current?: number; target?: number; unit?: 'utxos' | 'bytes'
}) {
  const measured = current != null && target != null && target > 0 && current <= target
  const count = (n: number) => unit === 'bytes' ? (n / 2 ** 30).toFixed(2) : format(n)
  const suffix = unit === 'bytes' ? 'GiB' : unit === 'utxos' ? 'UTXO' : '区块'
  return (
    <div className="job">
      <div><strong>{label}</strong><span>{description}</span></div>
      {measured && <>
        <progress aria-label={label} max={target} value={current} />
        <div><small>{count(current)} / {count(target)} {suffix}</small>
          <small>{(Math.floor(current / target * 1000) / 10).toFixed(1)}%</small></div>
      </>}
    </div>
  )
}

export function ActivityPanel({ s, names, detailed }: {
  s: Snapshot; names: Record<Service, string>; detailed: boolean
}) {
  const a = s.activity
  const bg = s.bitcoin_history === 'validating'
  const busy = s.state !== 'ready' || bg || a?.startup || a?.snapshot || a?.bootstrap
  if (!a && !bg && (!s.diagnostic || s.recovery)) return null
  if (!detailed && (!busy || ['stopped', 'not_running', 'unconfigured', 'activation_required'].includes(s.state))) return null
  const delayed = !!a?.timeout_phase || [a?.lifecycle_probe, a?.progress_probe].some(p => p?.outcome === 'timeout')
    || s.diagnostic?.endsWith('TIMEOUT')
  const live = Object.keys(a?.processes || {}).length > 0
  const jobs = (Object.keys(names) as Service[]).filter(k => {
    const c = s.components[k]
    return ['syncing', 'waiting', 'starting'].includes(c.state) && c.current != null &&
      c.target != null && c.current < c.target
  })
  const active = a?.startup || a?.snapshot || a?.bootstrap || jobs.length > 0 || bg
  return (
    <section className="panel activity" aria-label="运行与采样">
      <div className="activity-heading">
        <h2><Activity />运行与采样</h2>
        {a && <span className={delayed ? 'late' : ''}>{a.timeout_phase ? timeout[a.timeout_phase] :
          delayed ? '部分采样超时' : '采集器用时 ' + duration(a.duration_ms)}</span>}
      </div>
      {active && <div className="jobs">
        {a?.startup && <Job label="Bitcoin 初始化" description={stages[a.startup] +
          (a.startup_percent != null ? ' · ' + a.startup_percent + '%' : '') +
          (a.startup_secs != null ? ' · 已持续 ' + elapsed(a.startup_secs) : '')} />}
        {a?.snapshot && <Job label="UTXO 快照" description={stages[a.snapshot]} {...a.snapshot_progress} />}
        {a?.bootstrap && <Job label="余额历史初始化" description={stages[a.bootstrap] +
          (a.imported != null ? ' · ' + format(a.imported) + ' UTXO' : '')} />}
        {jobs.map(k => {
          const c = s.components[k]
          return <Job key={k} label={names[k] + (k === 'bitcoin' ? ' 前台同步' : ' 追块')}
            description={'还差 ' + format(c.target! - c.current!) + ' 块'} current={c.current!} target={c.target!} />
        })}
        {bg && <Job label="Bitcoin 历史验证"
          description={a?.background ? '后台验证至快照基准' : '后台验证中，暂无验证高度'}
          current={a?.background?.height} target={a?.background?.target} />}
      </div>}
      {delayed && <p className="hint">{a?.timeout_phase === 'lifecycle'
        ? '仅显示有效期内的监控数据。本轮未能核对运行代次、数据盘和挖矿状态。'
        : '初始化、追块和历史验证期间，RPC 可能变慢。先看容器状态和下轮高度，连续超时再检查磁盘负载与日志。'}</p>}
      {a && <div className="measurements">
        <div className="measurement"><span>进度来源</span><strong>{origin[a.source]}</strong>
          <small>状态检查 {duration(a.lifecycle_ms)}{a.monitor_ms != null && ' · 独立监控 ' + duration(a.monitor_ms)}</small>
        </div>
        <Measurement label={a.source === 'inline' ? 'Bitcoin 采样' : '生命周期 · Bitcoin'} probe={a.lifecycle_probe} />
        <Measurement label={origin[a.source] + ' · Bitcoin'} probe={a.progress_probe} />
      </div>}
      {live && <details key={String(detailed || delayed)} open={detailed || !!delayed}>
        <summary><Server size={17} />容器运行状态<ChevronDown size={17} /></summary>
        <div className="runtime-table">
          {(Object.keys(names) as Service[]).map(k => {
            const p = a?.processes[k]
            return <div key={k}>
              <b>{names[k]}</b>
              <span className={p?.health === 'unhealthy' || p && ['dead','exited'].includes(p.state) ? 'failed' : ''}>
                {p ? runtime[p.state] + (p.health ? ' · ' + health[p.health] : '') : '暂无观测'}
              </span>
              <small>{p?.uptime_secs != null ? '已运行 ' + elapsed(p.uptime_secs) : '运行时长未知'}</small>
              <small>{p?.restarts != null ? '重启 ' + p.restarts + ' 次' : '重启次数未知'}</small>
            </div>
          })}
        </div>
        <small>容器健康检查与 RPC、同步和共识就绪分别判断。</small>
      </details>}
    </section>
  )
}
