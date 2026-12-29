// Offline UX review only. All identity, permission and node data below is fictional.
const $ = selector => document.querySelector(selector)
const mode = $('#mode')
const scene = $('#scene')
const view = $('#view')
const dialog = $('#confirm')
const attached = () => mode.value === 'app'
const hosted = () => mode.value === 'native'
const tabs = { overview: '概览', services: '同步与网络', mining: '挖矿', manage: '连接与授权' }
let tab = 'overview'
let phase = 'connected'
let mining = true
let plan = false
let removeOnly = false

const badge = (label, tone = '') => `<span class="status ${tone}">${label}</span>`
const button = (action, label, variant = 'primary') =>
  `<button type="button" data-action="${action}" class="${variant}">${label}</button>`
const rows = (title, entries) => `<section class="card block">
  <h2>${title}</h2>
  ${entries.map(([label, desc, state, tone]) => `<div class="row">
    <b>${label}</b><span class="desc">${desc}</span>${badge(state, tone)}
  </div>`).join('')}
</section>`

// The decorative server illustration has no status semantics.
const diagram = `<svg viewBox="0 0 360 270" aria-hidden="true" class="illustration">
  <defs>
    <linearGradient id="top" x2="1" y2="1">
      <stop stop-color="#fff"/><stop offset="1" stop-color="#bdceff"/>
    </linearGradient>
    <linearGradient id="edge">
      <stop stop-color="#728ae2"/><stop offset=".5" stop-color="#8ea3f2"/><stop offset=".51" stop-color="#4d61bc"/><stop offset="1" stop-color="#687ddf"/>
    </linearGradient>
    <g id="disk" stroke-linejoin="round">
      <path d="M-88 0V22L0 64 88 22V0" fill="url(#edge)" stroke="#566cc5"/>
      <path d="M0 -42 88 0 0 42 -88 0Z" fill="url(#top)" stroke="#768bd4"/>
      <path d="M-71 18 -62 22M-54 26 -45 30" stroke="#ddf4ff" stroke-width="4" stroke-linecap="round"/>
      <circle cx="67" cy="21" r="3.4" fill="#abfce5"/>
    </g>
  </defs>
  <g fill="none" stroke="#98aceb" opacity=".75">
    <path d="M-20 160 180 62 380 160M-20 195 180 97 380 195M-20 230 180 132 380 230M-20 265 180 167 380 265M-20 300 180 202 380 300" opacity=".5"/>
    <path d="M0 152 180 240 360 152M0 117 180 205 360 117M0 82 180 170 360 82M0 47 180 135 360 47" stroke-dasharray="3 5"/>
  </g>
  <g fill="#8098ea" stroke="white" stroke-width="2">
    <circle cx="40" cy="171" r="5"/><circle cx="286" cy="119" r="5"/><circle cx="320" cy="172" r="5"/>
  </g>
  <use href="#disk" x="180" y="158"/><use href="#disk" x="180" y="118"/><use href="#disk" x="180" y="78"/>
  <g transform="matrix(.64 .3 -.64 .3 180 78)" fill="none" stroke="#697dd4" stroke-width="2">
    <rect x="-39" y="-39" width="78" height="78" rx="11"/>
    <rect x="-26" y="-26" width="52" height="52" rx="7" fill="#91abff"/>
    <rect x="-14" y="-14" width="28" height="28" rx="4" fill="#f4f8ff"/>
  </g>
</svg>`
const hero = (status, tone, title, text, actions = '') => `<section class="hero">
  <div class="copy">${badge(status, tone)}<h2>${title}</h2><p>${text}</p>${actions}</div>${diagram}
</section>`
const metrics = items => `<div class="metrics">${items.map(([title, number, detail]) =>
  `<div class="card"><span class="small">${title}</span><strong>${number}</strong><small>${detail}</small></div>`
).join('')}</div>`

function pairing() {
  if (phase === 'claim') return `<div class="details">
    <h1>核对邀请与读取范围</h1>
    ${rows('节点端发来的示例邀请', [
      ['节点', 'Atlas · USDB testnet-v1', '私网可达', 'ok'],
      ['服务指纹', 'DEMO-ATLAS-40D1 · 请对照节点本机', '待核对', 'warn'],
      ['链 ID', '202610030 · 使用 Bitcoin 主网数据', '相符', 'ok']
    ])}
    <details><summary>查看创世哈希</summary><p>0xb0b6ebc9a6c2e051855c2d61dff9a51635ea1db09c898a3c0126e27b9e779314</p></details>
    <section class="card block"><h2>允许个人空间中的 Lin 查看</h2>
      <p class="desc">节点状态、同步进度与网络身份为必选。不会授予启停、升级、交易或读取密钥的权限。</p>
      <label class="check"><input id="extra" type="checkbox">同时查看挖矿状态</label>
      <div class="actions">${button('submit', '已核对，申请连接')}${button('first','取消','')}</div>
    </section>
  </div>`
  if (phase === 'pending') return hero('等待节点端批准', 'warn', '请在 Atlas 主机上核对请求',
    '账号 Lin · 应用实例 demo-01 · 请求指纹 DEMO-6FD2。申请读取节点状态' +
    (mining ? '及挖矿状态。' : '。') + '待批时限为 5 分钟。正式版仅节点管理员能在本机批准。',
    '<div class="actions">' + button('approve','模拟节点端批准') + button('deny','模拟拒绝','') + button('expire','模拟过期','') + '</div>')
  const starts = {
    first: ['连接已有的 USDB 节点', '从节点主机取得一次性邀请，先核对身份，再由主机批准。区块数据仍在原主机上。'],
    deny: ['节点管理员已拒绝请求', '没有取得读取权限。核对请求对象并在节点端创建新邀请。'],
    expire: ['本次申请已过期', '原邀请已失效。请在节点端创建新邀请，重新核对访问范围。'],
    revoked: ['节点已撤销授权', '本应用已清除连接。Atlas 继续运行，重新查看状态需要新的邀请。'],
    forgotten: ['已移除此设备上的连接', '节点端尚未确认撤销。请在 Atlas 本机撤销原授权，节点服务不受影响。']
  }
  const [title, text] = starts[phase]
  return hero('BuckyOS · 仅接入已有节点', '', title, text, button('claim','使用示例邀请')) +
    rows('配对前确认', [
      ['节点主机', '管理服务已启用私网接入，节点所有者可以审批', '本机确认'],
      ['应用实例', 'OOD 已允许目标端点，网页无需直连主机', '私网访问'],
      ['数据和权限', '可随时在节点端撤销。请勿粘贴真实令牌或私钥', '默认只读', 'ok']
    ])
}

function installation() {
  const native = hosted()
  return hero(native ? '规划中 · 等待平台支持' : 'Linux · 新装向导预览', native ? 'warn' : '',
    native ? '在 BuckyOS 上部署完整节点' : '在这台主机上创建节点',
    native ? '预览一个 App 托管多个服务的安装计划。当前尚不能从商店部署，已有节点可以选择接入模式。' :
      '主机检查未发现已有配置或待恢复的任务。先确认数据盘和节点身份，再以普通节点加入网络。',
    button('plan', plan ? '收起部署计划' : '预览部署计划')) +
    (plan ? rows('部署计划 · 不会执行', [
      ['数据盘', '选择独占数据盘，保留系统和其他应用所需资源', '待确认', 'warn'],
      ['P2P 身份', '创建新身份或从本机恢复已有身份，不接收私钥', '待选择', 'warn'],
      ['首次启动', '启动 Bitcoin，等待基线后启动索引与 USDB 链', '普通节点'],
      ['停机与移除', native ? '平台协调停止整套服务，默认保留链数据与身份' : '关闭管理页面不停止节点', '保留数据']
    ]) : rows('环境预检 · 模拟主机', [
      ['数据盘', '总量 2 TiB，可用 1.86 TiB，未开启 Ord', '符合', 'ok'],
      ['可用内存', '已扣除其他服务预留，剩余 48 GB', '符合', 'ok'],
      ['P2P 网络', 'USDB testnet-v1 · 31303 TCP 和 UDP', '待核对', 'warn'],
      [native ? '平台能力' : '运行环境', native ? '依赖多组件托管与安全停机机制' : 'Linux amd64 · systemd · Docker 与 Compose', native ? '未验证' : '符合', native ? 'warn' : 'ok']
    ]))
}

function services() {
  const sync = scene.value === 'sync'
  const waiting = scene.value === 'waiting'
  return rows('同步与网络', [
    ['Bitcoin Core', '967,961 / 967,961 · 前台链头已追平', '已同步', 'ok'],
    ['余额历史', '967,951 / 967,951 · 已达到当前稳定高度', '共识就绪', 'ok'],
    ['协议索引', '967,951 / 967,951 · ' + (sync ? '高度已追平，仍在建立系统状态' : '共识检查通过'), sync ? '等待就绪' : '共识就绪', sync ? 'warn' : 'ok'],
    ['USDB 链', sync ? '正在等待协议索引' : waiting ? '当前网络没有配置有效的 Seed' : '已核对网络身份与主机入网状态', sync ? '暂未启动' : waiting ? '等待入网' : '已入网', sync || waiting ? 'warn' : 'ok'],
    ['Bitcoin 历史验证', '后台独立进行，不计入前台同步进度', '验证中']
  ])
}

function connection() {
  const lost = scene.value === 'lost'
  if (!attached()) return rows('管理方式', [
    ['部署归属', hosted() ? '平台管理整套工作负载，停止前须安全写盘' : 'Linux 运维账号管理本机，界面独立运行', hosted() ? '规划中' : '本机'],
    ['管理入口', '关闭此页面不改变节点状态', '独立入口'],
    ['授权范围', '此预览不执行任何主机操作', '仅演示']
  ])
  return rows('当前连接', [
    ['访问者', '个人空间 · Lin · demo-01', '已登录', 'ok'],
    ['节点授权', 'Atlas · DEMO-ATLAS-40D1', lost ? '无法确认' : '剩余 26 天', lost ? 'warn' : 'ok'],
    ['读取范围', '节点状态与网络' + (mining ? '、挖矿状态' : ''), '只读'],
    ['节点控制', '启停、升级和修改收益地址均未开放', '无权限', 'dim']
  ]) + `<section class="card block"><h2>${lost ? '移除本地连接' : '撤销连接'}</h2>
    <p class="desc">${lost ? '无法联系节点。移除后仍需在节点本机撤销授权。' : '撤销后停止读取数据，原主机上的节点和挖矿继续运行。'}</p>
    <div class="actions">${button('disconnect', lost ? '仅移除本地连接' : '撤销授权并断开', 'danger')}</div>
  </section>`
}

function dashboard() {
  if (tab === 'manage') return connection()
  const state = scene.value
  if (state === 'lost') return hero('最后联系于 7 分钟前','warn','暂时无法确认节点状态',
    '已隐藏过期的观测。请检查主机和管理连接。不能据此认定节点已停机。',
    button('manage','查看连接')) + rows('检查顺序', [
      ['管理通路', '检查主机是否在线、私网是否可达、授权是否有效', '待确认','warn'],
      ['恢复后', '重新读取主机状态和任务记录，避免重复启停', '等待连接','dim']
    ])
  if (state === 'blocked') return hero('DEEP_REORG_HALTED','bad','节点保护已触发',
    '检测到持久的 Bitcoin 深度重组事故。请保留现场，在主机上核查恢复记录。重启不会解除保护。') +
    rows('处理要求', [['运维操作','由节点管理员按网络恢复流程处理，此处不提供解除保护操作','人工复核','bad']])
  if (state === 'stopped') return hero('主机已确认 · 8 秒前','dim','节点已停止',
    '本次停机已完成写盘。链数据和节点身份已保留，开机自启设置未改变。' + (attached() ? '启动需要联系节点管理员。' : '再次启动前请核对数据盘与版本。')) +
    rows('停机记录', [['USDB 链与索引','节点主机已确认服务退出与写盘完成','已停止','dim'],['Bitcoin Core','本次未选择保留运行','已停止','dim'],['管理服务','仍可查询停机结果和配置','在线','ok']])
  if (tab === 'services') return services()
  const ready = state === 'ready'
  if (tab === 'mining') {
    if (!mining) return hero('当前授权范围','dim','未授予挖矿状态读取权限','需要在节点端重新批准包含挖矿状态的邀请。',button('manage','查看授权'))
    return rows('挖矿状态', [
      ['当前工作',ready ? '运行配置与当前工作已核对' : '等待节点完成同步并加入网络',ready ? '正在挖矿' : '等待中',ready ? 'ok' : 'warn'],
      ['本机区块与收益','当前只读接口不包含收入。全网链头不代表本机出块。','未提供','dim']
    ])
  }
  const summary = {
    ready: ['已入网 · 8 秒前更新','ok', mining ? '节点可用，正在挖矿' : '节点已入网，可以使用','Bitcoin 历史验证仍在后台进行，不影响当前节点使用。', mining ? button('mining','查看挖矿状态') : button('services','查看同步详情')],
    sync: ['首次同步 · 8 秒前更新','','协议索引仍在准备','区块高度已追平，共识检查尚未通过。准备完成后 USDB 链将自动启动，无需重启。',button('services','查看等待原因')],
    waiting: ['等待入网 · 8 秒前更新','warn','需要配置同网 Seed','节点已启动。请由节点管理员核对网络和创世哈希，再添加可用的引导节点。无需重建数据。',button('services','查看网络详情')]
  }
  return hero(...summary[state]) + metrics([
    ['USDB 区块高度',state === 'sync' ? '—' : '154,516',ready ? '当前链头' : '尚未确认同步'],
    ['Bitcoin 高度','967,961','前台同步已追平'],
    ['稳定高度','967,951','按 10 个区块确认计算']
  ]) + services()
}

function render() {
  const connected = phase === 'connected'
  $('#role').textContent = attached() ? 'Lin · ' + (connected ? '只读接入' : '个人空间') :
    hosted() ? '原生托管 · 规划中' : '本机管理员 · 预览'
  $('#notice').textContent = hosted() ? '平台多组件能力待验证' : '本次演示不会修改节点或保存数据'
  $('#nav').innerHTML = connected ? Object.entries(tabs).map(([key, name]) =>
    `<button data-action="${key}" ${key === tab ? 'aria-current="page"' : ''}>${name}</button>`
  ).join('') : ''
  const top = `<div class="line"><h1>${tabs[tab]}</h1>
    <div class="route"><b>Atlas</b><span>/</span> USDB Testnet v1 <span>·</span> 202610030</div></div>`
  view.innerHTML = connected ? top + dashboard() : attached() ? pairing() : installation()
  view.focus({ preventScroll: true })
  window.scrollTo(0, 0)
}

function switchScene() {
  tab = 'overview'
  phase = scene.value === 'first' ? 'first' : 'connected'
  plan = false
  render()
}

function reset() {
  mining = !attached()
  scene.value = 'first'
  switchScene()
}

mode.addEventListener('change', reset)
scene.addEventListener('change', switchScene)
$('#reset').addEventListener('click', reset)
document.addEventListener('click', event => {
  const action = event.target.closest('button')?.dataset.action
  if (!action) return
  if (Object.hasOwn(tabs, action)) tab = action
  else if (action === 'submit') {
    mining = $('#extra').checked
    phase = 'pending'
  } else if (action === 'approve') {
    scene.value = 'ready'
    return switchScene()
  } else if (action === 'plan') plan = !plan
  else if (action === 'disconnect') {
    removeOnly = scene.value === 'lost'
    $('#dialog-title').textContent = removeOnly ? '仅移除本地连接？' : '撤销此连接的读取权限？'
    $('#confirm p').textContent = removeOnly
      ? '节点端尚未确认撤销。原授权可能仍然有效，请到 Atlas 本机撤销。'
      : 'Atlas 将停止向本应用提供状态。节点、挖矿和数据不受影响。再次接入需要新的邀请。'
    $('#confirm .danger').textContent = removeOnly ? '仅移除' : '确认撤销'
    dialog.returnValue = 'cancel'
    return dialog.showModal()
  } else phase = action
  render()
})
dialog.addEventListener('close', () => {
  if (dialog.returnValue !== 'revoke') return
  phase = removeOnly ? 'forgotten' : 'revoked'
  scene.value = 'first'
  mining = false
  tab = 'overview'
  render()
})
render()
