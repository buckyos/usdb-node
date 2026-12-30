import { MemoryStick } from 'lucide-react'
import type { Snapshot } from './api'

type Recovery = NonNullable<Snapshot['recovery']>
const serviceNames: Record<string, string> = {
  'btc-node': 'Bitcoin Core', 'balance-history': '余额历史', 'usdb-indexer': '协议索引',
  'usdb-chain': 'USDB 链', 'usdb-control-plane': '控制台', 'ord-server': 'Ord',
  'btc-snapshot-bootstrap': 'Bitcoin 快照导入', 'snapshot-loader': '快照加载',
  'script-registry-installer': '脚本注册表安装', 'usdb-chain-init': '链初始化',
  'paired-checkpoint-recovery': '检查点恢复',
}
const controller = {
  active: '运行中', inactive: '已停止', failed: '启动或运行失败',
  activating: '启动中', deactivating: '停止中', unknown: '暂未确认',
}
const reviews = {
  RESOURCE_CAPACITY_INSUFFICIENT: ['有效内存不足', '请先增加可用容量，核对虚拟机的最低内存、容器限制和外部服务预留。当前预算无法满足恢复条件。'],
  RESOURCE_TRANSITION_PENDING: ['上次资源切换尚未完成', '请先恢复原有容量并核对资源切换记录。完成原计划后再调整内存。'],
  RESOURCE_PLAN_INVALID: ['新预算未通过检查', '请核对节点的内存策略、各服务上限和系统预留。'],
  RESOURCE_INVENTORY_UNAVAILABLE: ['无法确认容器状态', '请检查 Docker 服务、访问权限和容器状态，等待下一轮采样。'],
} as const

export function recoverySummary(r: Recovery): [string, string] {
  if (r.reason !== 'RESOURCE_REBUDGET_REQUIRED') return [...reviews[r.reason]]
  if (r.action === 'up') return ['内存预算待更新', '已确认节点容器停运。启动时将重新检查当前容量和预算。']
  return ['内存缩减，需重新分配资源', '控制器无法在线下调配额。仍有活动容器，请结合下方高度和健康检查判断同步情况。']
}

const gb = (bytes: number) => (bytes / 1e9).toFixed(2) + ' GB'

export function RecoveryPanel({ r }: { r: Recovery }) {
  const delta = (r.current_bytes / r.recorded_bytes - 1) * 100
  const review = r.action === 'review'
  return (
    <section className="panel recovery" aria-label="资源恢复">
      <div className="recovery-heading">
        <h2><MemoryStick />资源恢复</h2>
        <span>{review ? '需先排查' : '新预算试算通过'}</span>
      </div>
      <div className="capacity">
        <div><small>原预算容量</small><strong>{gb(r.recorded_bytes)}</strong></div>
        <div><small>当前有效内存</small><strong>{gb(r.current_bytes)}
          {Math.abs(delta) >= 0.05 && <em>{delta > 0 ? '+' : ''}{delta.toFixed(1)}%</em>}</strong></div>
        <div><small>启动控制器</small><strong>{controller[r.controller]}</strong></div>
      </div>
      <p>活动容器　{r.active_services == null ? '暂未确认' :
        r.active_services.length ? r.active_services.map(k => serviceNames[k]).join('、') : '无'}</p>
      {review ? <p>暂缓停机。在节点终端运行 <code>usdb-node status --details</code> 核对原因。</p> :
        <ol>
          <li>在节点终端运行 <code>usdb-node resources</code> 复核预算。</li>
          {r.action === 'stop_then_up' && <li>安排维护窗口执行 <code>usdb-node down</code>，服务会短时中断。确认包括 Bitcoin 在内的节点容器全部停止。</li>}
          <li>执行 <code>usdb-node up</code>，再用 <code>usdb-node status --watch</code> 核对控制器和同步进度。</li>
        </ol>}
      <small>只读诊断 · {r.reason}</small>
    </section>
  )
}
