import { HardDrive } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { DiskObservation, DiskError, JournalReason } from './api'

const actions: Record<JournalReason, string> = {
  JOURNAL_PERMISSION: '监控服务无权读取系统日志。请管理员检查该服务的日志权限。',
  JOURNAL_UNSUPPORTED: '日志工具不支持采集参数。请核对工具包与 journalctl 版本。',
  JOURNAL_TIMEOUT: '读取内核日志超时。请检查宿主机负载和日志查询耗时。',
  JOURNAL_MISSING: '未找到 journalctl。请检查监控服务的运行环境。',
  JOURNAL_INCOMPLETE: '无法确认本次启动的内核日志完整可读。请检查日志留存和访问范围。',
  JOURNAL_OUTPUT_LIMIT: '匹配记录超过读取上限。请尽快在宿主机检查内核错误。',
  JOURNAL_UNAVAILABLE: '日志采集不可用。请在节点上查看 usdb-node monitor status。',
}
const errors: Record<DiskError, string> = {
  io_error: '块设备 I/O 错误', ata_link_error: 'ATA 链路错误',
  filesystem_error: '文件系统错误', filesystem_read_only: '文件系统转只读或关闭',
}

export function DiskPanel({ disk, served, detailed }: { disk: DiskObservation; served: number; detailed: boolean }) {
  const at = 'at_ms' in disk ? disk.at_ms : undefined
  const [expired, setExpired] = useState<number>()
  useEffect(() => {
    if (!at) return
    const timer = window.setTimeout(() => setExpired(at), Math.max(0, 180_000 - (served - at)))
    return () => window.clearTimeout(timer)
  }, [at, served])
  const stale = disk.status === 'stale' || (at && (expired === at || served < at || served - at >= 180_000))
  const entries = !stale && disk.status === 'available' ? Object.entries(disk.counts) : []
  const fault = entries.length > 0
  const title = stale ? '采样已过期' : disk.status === 'inactive' ? '暂无采样'
    : disk.status === 'unavailable' ? '采集不可用' : fault ? '发现内核错误' : '未发现匹配错误'
  if (!detailed && (disk.status === 'inactive' || (disk.status === 'available' && !fault && !stale))) return null
  return (
    <section className="panel disk" aria-label="磁盘与文件系统">
      <div className="recovery-heading">
        <h2><HardDrive />磁盘与文件系统</h2>
        <span data-tone={fault ? 'error' : !stale && disk.status === 'available' ? 'normal' : 'unknown'}>{title}</span>
      </div>
      {stale ? <p>等待新的内核日志采样。当前无法判断磁盘错误情况。</p>
        : disk.status === 'unavailable' ? <p>{actions[disk.reason]} <code>{disk.reason}</code></p>
        : disk.status === 'inactive' ? <p>请确认节点监控服务正在运行。</p>
        : <>
          {fault && <p>{entries.map(([key, count]) => errors[key as DiskError] + ' × ' + count).join('、')}。请在宿主机核对内核日志和存储路径。</p>}
          {disk.status === 'available' && disk.truncated && <p>采样已达 128 条上限，实际错误可能更多。</p>}
          <p>仅统计宿主机本次启动以来最近 24 小时的可见日志，无法据此判断硬件是否完好。</p>
        </>}
      {at && <small>采样时间　{new Date(at).toLocaleString('zh-CN')}</small>}
    </section>
  )
}
