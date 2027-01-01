import { useState } from 'react'
import { ArrowUpRight, Check, Copy, Link2, Network, Terminal } from 'lucide-react'

const handbook = 'https://github.com/buckyos/usdb/blob/master/doc/handbook/node/install.md'
const pairing = 'https://github.com/buckyos/usdb-node/blob/main/docs/m2.md'
export const inviteCommand = 'sudo -u usdbnode-pair usdbnode-pair invite'

export function Command({ text }: { text: string }) {
  const [result, setResult] = useState('')
  return (
    <div className="snippet">
      <code>{text}</code>
      <button
        type="button"
        aria-label={'复制命令 ' + text}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text)
            setResult('已复制')
          } catch {
            setResult('请手动复制')
          }
        }}
      >
        {result === '已复制' ? <Check size={15} /> : <Copy size={15} />}
        <span aria-live="polite">{result || '复制'}</span>
      </button>
    </div>
  )
}

export function Onboarding({ connect, http }: { connect: () => void; http?: () => void }) {
  return (
    <section className="getting-started" aria-labelledby="welcome">
      <div className="welcome">
        <img src="/node.svg" alt="" />
        <div className="status">
          <Network size={17} /> USDB Node · 快速开始
        </div>
        <h1 id="welcome">连接你的 USDB 节点</h1>
        <p>在这里查看同步进度、服务状态和磁盘健康。节点在 Linux 主机上独立运行。</p>
        <div className="paths">
          <button className="primary" onClick={connect}>
            <Link2 size={17} />
            已有邀请，连接节点
          </button>
          {http && <button onClick={http}>用临时 HTTP 票据登录</button>}
        </div>
      </div>
      <div className="panel tutorial">
        <h2>
          <Terminal /> 在节点主机上准备
        </h2>
        <ol>
          <li>
            <h3>安装并启动节点</h3>
            <p>
              已有节点可跳过。新装请先核对网络版本、内存和数据盘，按照
              <a href={handbook} target="_blank" rel="noreferrer">
                节点安装手册
                <ArrowUpRight />
              </a>
              安装工具包。切到运维账号（默认 usdb），按顺序执行，每一步通过后再继续。
            </p>
            <details>
              <summary>查看新节点命令</summary>
              <Command text="usdb-node setup" />
              <Command text="usdb-node doctor" />
              <Command text="usdb-node up" />
            </details>
          </li>
          <li>
            <h3>检查状态，启用只读连接</h3>
            <p>
              核对网络和节点身份。按
              <a href={pairing} target="_blank" rel="noreferrer">
                接入指南
                <ArrowUpRight />
              </a>
              启用采集器和配对服务，确认 OOD 可以访问节点。同步期间也可接入。
            </p>
            <Command text="usdb-node status" />
          </li>
          <li>
            <h3>生成邀请并在主机上批准</h3>
            <p>在管理终端生成邀请，5 分钟内粘贴到应用。核对指纹并在主机批准后，将自动打开概览。</p>
            <Command text={inviteCommand} />
            <button className="primary" onClick={connect}>
              <Link2 size={17} />
              粘贴邀请
            </button>
          </li>
        </ol>
      </div>
    </section>
  )
}
