import {
  Activity,
  ArrowRight,
  Blocks,
  CheckCircle2,
  CircleAlert,
  Clock3,
  Cpu,
  Network,
  ShieldCheck,
} from 'lucide-react'
import type { Member, Mining, NodeState, Phase, Service, Snapshot } from './api'
import { DiskPanel } from './disk'
import { ActivityPanel } from './activity'
import { recoverySummary, RecoveryPanel } from './recovery'

const names: Record<Service, string> = {
  bitcoin: 'Bitcoin Core',
  balance_history: '余额历史',
  usdb_indexer: '协议索引',
  usdb_chain: 'USDB 链',
}
const phases: Record<Phase, string> = {
  ready: '已就绪',
  waiting: '等待中',
  syncing: '同步中',
  starting: '启动中',
  stopped: '已停止',
  failed: '异常',
  unknown: '未知',
}
const members: Record<Member, string> = {
  FIRST_NODE: '已确认首节点',
  CONNECTED: '已连接',
  SEED_REQUIRED: '缺少 Seed',
  WAITING_FOR_PEERS: '等待对等节点',
  SYNCING: '追赶链头',
  UNKNOWN: '暂未确认',
}
const work: Record<Mining, string> = {
  ACTIVE: '正在挖矿',
  DISABLED: '未启用',
  WARMING_UP: '正在准备',
  SWITCHING: '角色切换中',
  FAILED: '任务失败',
  BLOCKED: '已阻断',
  WAITING: '等待工作',
  UNKNOWN: '暂未确认',
}
const history = { validated: '验证完成', validating: '后台验证中', unknown: '暂无观测' }
const height = (n: number | null) => (n == null ? '—' : n.toLocaleString('en-US'))
export const date = (ms: number) => new Date(ms).toLocaleString('zh-CN', { hour12: false })

const diagnostics: Record<NonNullable<Snapshot['diagnostic']>, [string, string]> = {
  RESOURCE_INVALID: [
    '资源配置检查未通过',
    '请用 usdb-node status --details 核对主机内存总量和容器配额。虚拟机还需检查气球内存。组件可能仍在运行。',
  ],
  RESOURCE_UNAVAILABLE: [
    '无法确认运行资源',
    '请检查 Docker 是否可访问，并用 usdb-node status --details 核对运行中的容器配额。',
  ],
  BITCOIN_RPC_TIMEOUT: [
    'Bitcoin RPC 响应超时',
    '本轮未取得 Bitcoin 高度。其他组件按各自的观测显示。若连续超时，请检查 Core 日志和磁盘负载。',
  ],
  BITCOIN_PROBE_TIMEOUT: [
    'Bitcoin 采样程序超时',
    '本轮未取得 Bitcoin 高度。请检查主机上的 Docker 响应和监控采集时限。',
  ],
  BITCOIN_UNAVAILABLE: [
    '暂时无法读取 Bitcoin 进度',
    '请检查 Bitcoin Core 和 RPC 连接。其他组件仍显示本轮取得的数据。',
  ],
  COLLECTION_TIMEOUT: [
    '本轮采集超时',
    '仅显示本轮已完成的检查。缺少高度的组件尚未返回结果，节点整体状态有待确认。',
  ],
}

function summary(s: Snapshot): [string, string] {
  if (s.incident === 'DATA_READ_ONLY') {
    return [
      '节点数据盘已只读',
      '节点无法正常写入。显示的高度可能已停滞。请保留现场，先检查主机存储和内核日志，暂缓升级或重启。',
    ]
  }
  const blocked = s.incident === 'DEEP_REORG_HALTED'
  if (s.state === 'unknown' && s.activity?.timeout_phase === 'bitcoin' && s.activity.source === 'monitor') {
    return ['Bitcoin 状态检查超时', '下方高度来自有效期内的独立监控记录。本轮无法确认节点整体就绪或挖矿状态。']
  }
  if (!blocked && s.recovery) return recoverySummary(s.recovery)
  if (!blocked && s.diagnostic && s.state !== 'degraded') return diagnostics[s.diagnostic]
  if (!blocked && s.state === 'starting' && s.activity?.startup) {
    return ['Bitcoin 正在初始化', 'Core 正在准备链状态，RPC 暂时无法返回高度。请查看下方启动阶段，等待本轮初始化完成。']
  }
  const btc = s.components.bitcoin
  if (s.state === 'syncing' && btc.state === 'syncing' && btc.current != null &&
      btc.target != null && btc.current < btc.target) {
    return [
      'Bitcoin 正在同步',
      `距离已知链头还差 ${height(btc.target - btc.current)} 个区块。余额历史和协议索引会随上游进度更新。`,
    ]
  }
  const notReady = (['balance_history', 'usdb_indexer'] as const).find(
    (k) => s.components[k].consensus_ready === false
  )
  const descriptions: Record<NodeState, [string, string]> = {
    unconfigured: [
      '尚未配置节点',
      '请先核对运维账号、网络和配置路径。确认是全新节点后，再在主机上执行 usdb-node setup。',
    ],
    activation_required: [
      '等待版本切换',
      '新工具与配置的镜像版本不同。请在主机运行 usdb-node upgrade-plan，核对升级和数据影响。',
    ],
    not_running: [
      '节点尚未运行',
      '未取得完整停机回执。请用 usdb-node top 核对 Bitcoin 和各组件的实际状态。',
    ],
    stopped: ['节点已停止', '已取得停机回执并核对进程。请在主机上确认开机自启策略。'],
    starting: [
      '正在启动节点',
      '正在准备运行环境或等待依赖。使用 usdb-node status --watch 查看当前阶段，无需重复启动。',
    ],
    syncing: [
      notReady ? names[notReady] + '仍在准备' : '节点正在同步',
      notReady
        ? '共识检查尚未通过，即使高度追平仍需等待。满足条件后控制器会继续启动。'
        : '请等待上游同步完成。当前阶段有进展时无需重启。',
    ],
    awaiting_peers:
      s.membership === 'SEED_REQUIRED'
        ? ['需要配置同网 Seed', '核对网络和创世哈希，在主机运行 usdb-node peers status 检查引导节点。']
        : ['正在等待其他节点', '请核对同网节点和 P2P 连通性。管理页面可以访问，尚未确认链已入网。'],
    ready: [
      s.mining?.state === 'ACTIVE' ? '节点可用，正在挖矿' : '节点已入网，可以使用',
      s.bitcoin_history === 'validating'
        ? 'Bitcoin 历史验证仍在后台进行，前台同步和核心检查已通过。'
        : '节点工具已确认入网，余额历史和协议索引的共识检查已通过。',
    ],
    degraded: [
      '部分服务异常',
      '请在主机运行 usdb-node top 和 usdb-node status --details，核对异常服务及日志。',
    ],
    blocked: blocked
      ? ['深度重组保护已触发', 'DEEP_REORG_HALTED · 请保留现场并核查恢复记录。重启无法解除此保护。']
      : [
          '节点需要人工检查',
          '请保留现有配置与数据，优先检查未完成的升级和 usdb-node status --details，不要重新初始化。',
        ],
    unknown: [
      '暂时无法确认就绪状态',
      '观测不足或检查结论不一致。请检查主机上的监控、生命周期与入网状态。',
    ],
  }
  return descriptions[s.state]
}

function progressDetail(s: Snapshot, service: Service): string {
  const c = s.components[service]
  if (s.diagnostic === 'COLLECTION_TIMEOUT' && c.state === 'unknown' && c.current == null) {
    return '本轮未取得进度'
  }
  if (service === 'bitcoin') {
    if (s.diagnostic?.startsWith('BITCOIN_')) return diagnostics[s.diagnostic][0]
    return '历史验证 · ' + history[s.bitcoin_history]
  }
  if (service === 'usdb_chain') return members[s.membership]
  if (c.consensus_ready == null) return '暂无共识观测'
  return c.consensus_ready ? '共识检查通过' : '等待共识就绪'
}

function TransactionIndex({ s }: { s: Snapshot }) {
  const item = s.txindex
  const progress = item && 'index_height' in item
  const labels = {
    READY: '已追平本地链',
    INDEXING: '正在建索引',
    DISABLED: '未启用',
    WAITING: '等待 Bitcoin',
    BLOCKED_CONFIG: '配置异常',
    UNAVAILABLE: '采样不可用',
  }
  const phase = item?.state === 'READY' ? 'ready' : item?.state === 'INDEXING' ? 'syncing' : 'unknown'
  return (
    <div className="row">
      <b>Bitcoin 交易索引</b>
      <span>{progress ? height(item.index_height) + ' / ' + height(item.core_height) : '—'}</span>
      <small>{progress ? '索引高度 / 本地链高' : '按交易 ID 查询 · txindex'}</small>
      <span className={'status ' + phase}>{item ? labels[item.state] : '未报告'}</span>
    </div>
  )
}

function Services({ s }: { s: Snapshot }) {
  return (
    <section className="panel">
      <h2>
        <Blocks />
        同步进度
      </h2>
      {(Object.keys(names) as Service[]).map((k) => {
        const c = s.components[k]
        const missing = c.state === 'unknown' && c.current == null
        return (
          <div className="row" key={k}>
            <b>{names[k]}</b>
            <span>
              {height(c.current)}
              {c.target != null && ' / ' + height(c.target)}
            </span>
            <small>{progressDetail(s, k)}</small>
            <span className={'status ' + c.state}>{missing ? '暂无数据' : phases[c.state]}</span>
          </div>
        )
      })}
      <TransactionIndex s={s} />
    </section>
  )
}

function Details({ items }: { items: [string, string | number][] }) {
  return (
    <dl>
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export const tabs = { overview: '概览', services: '同步与网络', mining: '挖矿', maintenance: '维护' }
export type Tab = keyof typeof tabs

export function Overview({ s, tab, navigate, remote = false }: { remote?: boolean; s: Snapshot; tab: Tab; navigate: (tab: Tab) => void }) {
  const [title, detail] = summary(s)
  const { network: n, components: c } = s
  const active = s.mining?.state === 'ACTIVE'
  const danger = s.state === 'blocked' || s.state === 'degraded'
  const Icon = danger ? CircleAlert : s.state === 'ready' ? CheckCircle2 : Clock3
  return (
    <>
      <div className="context">
        <h1>{tabs[tab]}</h1>
        <span>
          {n.bundle} <i>·</i> Chain ID {n.chain_id}
          {remote && <> <i>·</i> 节点 {s.node_id.slice(-8)}</>}
        </span>
      </div>
      {(tab === 'overview' || danger || (tab === 'services' && s.diagnostic)) && (
        <section className={'hero ' + (danger ? 'alert' : '')}>
          <div>
            <div className={'status ' + s.state}>
              <Icon size={17} />
              {s.state === 'ready' ? members[s.membership] : remote ? '节点观测' : '本机观测'}
              <span> · {date(s.observed_at_ms)}</span>
            </div>
            <h2>{title}</h2>
            <p>{detail}</p>
            {s.state === 'degraded' && s.diagnostic && <p>{diagnostics[s.diagnostic][0]}</p>}
            {tab === 'overview' && (
              <button
                className="primary"
                onClick={() => navigate(danger ? 'maintenance' : active ? 'mining' : 'services')}
              >
                {danger ? '查看诊断信息' : active ? '查看挖矿状态' : '查看同步与网络'}
                <ArrowRight size={17} />
              </button>
            )}
          </div>
          <img className="art" src="/node.svg" alt="" />
        </section>
      )}
      {tab === 'overview' && (
        <section className="metrics">
          <article>
            <Blocks />
            USDB 区块高度<strong>{height(c.usdb_chain.current)}</strong>
          </article>
          <article>
            <Activity />
            Bitcoin 高度<strong>{c.bitcoin.current == null && s.diagnostic ? '暂无数据' : height(c.bitcoin.current)}</strong>
          </article>
          <article>
            <Network />
            入网状态<strong>{members[s.membership]}</strong>
          </article>
        </section>
      )}
      {s.recovery && (tab === 'overview' || tab === 'maintenance') && <RecoveryPanel r={s.recovery} />}
      {s.disk && (tab === 'maintenance' || tab === 'overview') &&
        <DiskPanel disk={s.disk} served={s.served_at_ms} detailed={tab === 'maintenance'} />}
      {(tab === 'overview' || tab === 'services') && <>
        <ActivityPanel s={s} names={names} detailed={tab === 'services'} />
        <Services s={s} />
      </>}
      {tab === 'services' && (
        <section className="panel">
          <h2>
            <Network />
            网络身份
          </h2>
          <Details
            items={[
              ['网络包', n.bundle],
              ['Chain ID', n.chain_id],
              ['Network ID', n.network_id],
              ['Bitcoin 来源', n.bitcoin_network],
              ['创世哈希', n.genesis_hash],
              ['规则注册表', n.activation_registry_id],
            ]}
          />
        </section>
      )}
      {tab === 'mining' && (
        <section className="panel">
          <h2>
            <Cpu />
            挖矿状态
          </h2>
          {s.mining ? (
            <Details
              items={[
                ['当前工作', work[s.mining.state]],
                [
                  '可用工作',
                  s.mining.work_available === null
                    ? '未知'
                    : s.mining.work_available
                    ? '已核对'
                    : '等待中',
                ],
              ]}
            />
          ) : (
            <p>未开启挖矿状态读取权限。需要节点管理员在采集器和管理服务两端启用此选项。</p>
          )}
          <p>当前版本不展示收益和矿工地址。全网链头不能用来判断本机是否出块。</p>
        </section>
      )}
      {tab === 'maintenance' && (
        <section className="panel">
          <h2>
            <ShieldCheck />
            只读诊断
          </h2>
          <Details
            items={[
              ['管理实例', s.node_id],
              ['节点工具包', s.kit_release],
              ['运行状态', s.state],
              ...(s.diagnostic ? [['采集诊断', s.recovery ? title : diagnostics[s.diagnostic][0]] as [string, string]] : []),
              [
                '阻断事件',
                s.incident === 'clear'
                  ? '本次检查未发现'
                  : s.incident === 'unknown'
                  ? '未知'
                  : s.incident,
              ],
              ['最早观测', date(s.observed_at_ms)],
              ['最近读取', date(s.served_at_ms)],
              ['快照协议', s.schema_version],
            ]}
          />
          {s.incident === 'DATA_READ_ONLY' && (
            <p>数据目录所在的文件系统为只读。请在主机上核对挂载状态、磁盘健康和首次 I/O 错误时间。</p>
          )}
          <p>
            工具包版本不代表实际运行的镜像版本。请在主机运行 <code>usdb-node status --details</code>{' '}
            核对。关闭本页不会改变节点状态。
          </p>
        </section>
      )}
    </>
  )
}
