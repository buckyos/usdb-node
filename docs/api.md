# 管理 API 与状态契约草案

[服务架构](architecture.md) · [授权与隐私](authorization.md) · [快照 Schema](../contracts/snapshot.schema.json)

[M1 本机实现](m1.md) 注册下列五条接口，连接固定为 `local`。[M2 BuckyOS 应用](m2.md) 实现下文的配对和只读接口。示例来自合成观测，时间以样例自己的 `served_at_ms` 为准。

| 本机接口 | 当前行为 |
| --- | --- |
| `POST /api/v1/login` | 仅同源 JSON 请求体，唯一字段 `ticket`。成功设置 HttpOnly Cookie 并返回本标签页的 `proof` |
| `GET /api/v1/session` | 返回 mode、subject、expires_in 和本机服务允许的权限上限。实际范围看快照的 scopes |
| `GET /api/v1/connections` | 仅有一条记录，包含 id、alias 和 mode |
| `GET /api/v1/connections/local/snapshot` | 校验快照后按协商版本返回白名单字段。管理进程首次读取有效快照后固定节点和网络身份 |
| `POST /api/v1/logout` | 服务端注销会话并清空 Cookie，返回 204 |

除登录外，上述请求同时需要 Cookie 和 `X-USDBNode-Proof` 请求头。POST 必须携带匹配的 Origin。拒绝查询参数。节点 CLI、旧控制台和 Explorer 不提供这些接口。

## M2 应用同源 API

Linux 管理服务与 BuckyOS 应用后端实现同一组界面接口。前端不得直连远端管理端口。所有响应禁止缓存，除明确的登录入口外，先认证再查连接或节点。状态变化只用 POST，并校验会话、Origin 和防伪令牌。

| 方法和路径 | 语义 |
| --- | --- |
| `GET /api/v1/session` | 通过 verify-hub 核验所有者，返回 mode、subject、expires_in 和 proof。后续每条请求同时带 Cookie 和 X-USDBNode-Proof |
| `GET /api/v1/connections` | 仅列当前主体有权管理的绑定记录，不返回密钥。可选的临时 HTTP 条目使用 `id=lan`、`transport=http`、固定来源地址作为别名，状态为 `locked` 或 `active` |
| `POST /api/v1/connections/lan/login` | 仅配置了 HTTP 来源时可用。请求体只接受 `ticket`，由 Worker 兑换并保存节点会话。返回 `connected`，不返回节点 Cookie 或 proof |
| `GET /api/v1/connections/lan/snapshot` | 仅当前所有者会话可读。校验 M1 快照、节点 ID 和网络，未登录或超时返回 `LAN_LOGIN_REQUIRED` |
| `POST /api/v1/connections/lan/logout` | 请求体为空对象。清除当前 Worker 会话并请求节点注销，返回 `signed_out` 或 `local_only` |
| `POST /api/v1/pairings/preview` | 只校验 invitation 中的私网目标、网络、期限、范围及节点 CA 指纹。无出站连接，不消费邀请 |
| `POST /api/v1/pairings` | 仅限获准的实例所有者。请求体含一次性 invitation、确认的 ca_sha256 和选择的 scopes，返回 202、局部申请 ID、请求指纹、失效时间和最小轮询间隔 |
| `GET /api/v1/pairings/{id}` | 仅创建者查看本地申请，状态为 pending、approved、active、denied、expired、cancelled 或 revoked。申请与连接使用同一 App 本地 ID |
| `GET /api/v1/connections/{id}/snapshot` | 读取当前授权的[节点快照](../contracts/examples/ready.json)。校验响应主体、网络与时效，检查返回 scopes 是当前绑定允许的子集 |
| `POST /api/v1/connections/{id}/disconnect` | `revoke` 请求节点撤销本连接，`forget` 只删除本地绑定。分别报告 `revoked` 或 `local_only`，后者不能显示为节点端撤销成功 |

配对连接 ID 是按主体隔离的随机引用，节点 ID 是主机管理实例的稳定标识。`lan` 独立于配对流程，不接受浏览器提供的目标地址。Linux 默认一条本地连接，不向本地连接提供解除远程授权的错误入口。本机创建邀请、审批、列出授权和强制撤销走运维账号的 Unix socket，独立于 App 会话。

## App 后端与节点之间

| 路由 | 身份与约束 |
| --- | --- |
| `POST /pair/v1/claims` | 专用 TLS 入口。邀请证明、CSR、主体、实例和范围，原子消费后返回 `claim_id`、仅一次展示的查询凭据、失效时间和轮询下限 |
| `POST /pair/v1/result` | 仅使用请求体中的 claim_id 及专用查询凭据。待批返回 202，批准后只交付该 CSR 对应的证书。到期、拒绝、领取窗口关闭后不可继续 |
| `GET /node/v1/capabilities` | 强制 mTLS。验证授权和持钥，首次激活。返回授权 ID、节点 ID、网络绑定、支持的快照版本和有效权限 |
| `GET /node/v1/snapshot` | 强制 mTLS 和 node.read。按绑定过滤，返回与同源快照相同的字段。不能指定其它节点、地址或任意 RPC |
| `POST /node/v1/revoke-self` | 强制 mTLS，只撤销当前凭据对应的授权，不能修改其它授权 |

查询凭据和私钥永不返回浏览器。批准结果若需重取，仅在激活前、原申请和有效领取窗口内返回同一证书。激活、撤销与过期检查原子化。配对入口有未完成领取时只保留对应申请的轮询路径，不重新开放认领。

## 状态投影

主机按[快照契约](../contracts/snapshot.schema.json)重建有限白名单。禁止透传上游 JSON，未知字段和范围拒绝。最大 256 KiB，要求 JSON 唯一键，计数与高度限非负安全整数，超范围或缺失按未知处理，不截断。

基础快照使用 `usdbnode.snapshot.v1`。v2 增加必填的 `diagnostic` 枚举。v3 要求 `activity`，可同时携带诊断。v4 只用于阻断状态的资源恢复诊断，要求 `diagnostic` 和 `recovery`，可以没有进度样本。v5 携带独立监控的 `activity` 和 `disk`，仍允许同一份快照携带符合 v4 约束的资源恢复诊断。v6 增加可选交易索引的观测 `txindex`，沿用同一份生命周期采样。能力查询保留 `version` 为 v1，另用 `versions` 列出支持的版本。节点读取服务、本机管理服务和 BuckyOS Worker 各自先校验输入，再按请求能力返回投影。未知输入版本直接拒绝。

新版客户端 GET 快照时同时声明以下能力，每个请求头保留独立的版本值。

| 请求头 | 值 | 未声明时 |
| --- | --- | --- |
| `X-USDBNode-Accept-Txindex` | `usdbnode.snapshot.v6` | 移除 `txindex` 后按实际保留的磁盘、恢复、进度、诊断字段回退至 v5 至 v1 |
| `X-USDBNode-Accept-Disk` | `usdbnode.snapshot.v5` | 移除 `disk`，有恢复诊断时回退至 v4，否则回退至 v3 |
| `X-USDBNode-Accept-Recovery` | `usdbnode.snapshot.v4` | 移除 `recovery`，有运行采样时回退至 v3，否则回退至 v2 |
| `X-USDBNode-Accept-Activity` | `usdbnode.snapshot.v3` | 移除 `activity`，有诊断时回退至 v2，否则回退至 v1 |
| `X-USDBNode-Accept-Snapshot` | `usdbnode.snapshot.v2` | v2 移除诊断，回退至 v1 |

逐级降级时保持原有状态、时间和授权范围。新客户端仍可读取旧端点。节点文件读取端需要在采集器之前升级。

`txindex` 只使用工具包 `status --json` 已提供的同轮观测，属于 `node.read`。状态为 `DISABLED`、`WAITING`、`INDEXING`、`READY`、`UNAVAILABLE` 或 `BLOCKED_CONFIG`。只有建索引和已追平状态携带 `index_height`、`core_height`。就绪必须同时具备同步标志、非零链高和相同的索引高度。跨高度的矛盾观测或采样超时不能继续声明就绪。该行不改变节点的整体判断，也不能证明用户可通过任意 RPC 查询交易。旧工具没有该项时页面显示“未报告”，不补采、不推测是否开启。停机确认只要求现役组件清单，若有旧进程仍在运行，依然拒绝确认停机。

`disk` 只读取独立监控 `usdb-node-monitor:v2` 的 `disk_health`，使用现有 `node.read`。有效范围为宿主机本次启动内最近 24 小时。可用时只传采样时间、四种错误的计数和截断标志，采集失败时只传采样时间和固定原因枚举。没有原始日志、设备名、路径或上游提示。超过 180 秒或时间不可信时单独降为 `stale`，未运行显示 `inactive`。旧工具包未提供该证据时保持原快照版本。维护页展示采样范围与状态，概览在有错误、不可用或过期时提醒。磁盘日志不参与节点就绪或停机决策。

`recovery` 只取自本轮 `checks.resources.recovery`，独立监控仅补充进度。读权限可见原容量和当前有效内存（字节）、控制器状态、固定服务名列表、原因和动作枚举。列表缺失表示状态未知，空列表表示没有活动容器。仅当工具包确认新预算可行、当前容量下降且容器清单有效时，`RESOURCE_REBUDGET_REQUIRED` 才允许显示 `stop_then_up` 或 `up`。容量不足、切换未完成、配置无效或容器清单不可用只能显示 `review`。本地化操作提示由页面生成，快照中不传递命令、容器 ID、环境变量或原始错误。只读磁盘、持久事故或升级未完成时不提供资源恢复步骤。

`activity.source` 区分独立监控 `monitor`、生命周期同轮进度 `inline` 和进度命令 `cli`。`duration_ms` 与 `lifecycle_ms` 分别为采集总耗时和生命周期查询耗时，独立监控另计 `monitor_ms`。探测只允许固定的结果码、方法名与耗时。阶段、后台高度和容器状态均为可选证据。禁止输出容器 ID、路径、命令行、日志和原始 RPC 数据。

| 诊断码 | 含义 |
| --- | --- |
| `BITCOIN_RPC_TIMEOUT`、`BITCOIN_PROBE_TIMEOUT`、`BITCOIN_UNAVAILABLE` | 分别为 RPC 超时、宿主采样程序超时和其他观测不可用。Bitcoin 高度和历史验证均未知 |
| `COLLECTION_TIMEOUT` | 超时阶段见 `activity.timeout_phase`。包括独立监控部分结果、进度命令超时、状态命令超时、工具包预算耗尽以及状态检查中的 Bitcoin 超时。仅展示可核验的数据，缺失的高度不能证明节点重启 |
| `RESOURCE_INVALID`、`RESOURCE_UNAVAILABLE` | 数据配置已通过检查，但运行资源检查未通过或不可用。保留 blocked，独立展示可验证的进度 |

诊断快照不能报告 ready 或正在挖矿。数据盘只读和深度重组事故优先。生命周期 READY 且进度为 SYNCING、IMPORTING 或 VERIFYING 时，若已确认入网、事故检查正常、至少一个组件在同步且没有未知或失败组件，页面显示同步中。

| 输入 | 用途 | 不可推断的结论 |
| --- | --- | --- |
| `status --json` / `usdb-node-status:v3` | 生命周期、实际入网结果、运行检查和挖矿状态 | 非零退出码也可能是正常同步。只解析版本匹配且完整的结构化输出 |
| `usdb-console-monitor:v1`，必要时受控采集 `status --progress-json` / `usdb-node-progress:v5` | 组件高度、阶段、后台验证。保留原始采样时间 | progress 的 overall_state 与生命周期使用不同枚举。未观察到运行不表示已经安全停机 |
| `usdb-node-observation:v1` | readiness、持久事故、采样质量和链头 | 进度相等、RPC 可用和共识就绪相互独立。事故不可读不能解释为已解除 |
| Linux 数据目录的文件系统状态 | 当工具报告数据配置有效时，由采集器检查四个核心组件所在文件系统的只读标志 | 容器健康检查成功和链 RPC 能读到高度都不能证明数据仍能写入。只读判定不解释硬件故障原因 |
| 受信任的 node kit 清单与网络包 | 工具版本和网络元组。与当前配置、运行时可获得的身份和已配对元组交叉检查 | 工具安装版本不能代表正在运行的镜像。网络一致不能替代升级兼容检查 |
| 本机停机回执、controller 与 `top --json` | 确认显式停机后核心和已启用的可选工作负载确实停止 | 无回执只能说明尚未运行。保留 Bitcoin 单独报告，不能用全停样例 |

服务端按以下顺序决定能否返回 HTTP 200。

1. 校验身份、有效授权、网络及协议版本。与登记的网络元组存在冲突则停止读取，不将其它网络的观测合并。缺少可信的网络绑定时禁止远程配对。
2. 按目标网络和同一运行代次合并数据。生命周期、事故、组件探测分别检查观察时间。过期的可选组件字段置空或 unknown，过期的必要观测拒绝服务。以最老的有效参与样本为 `observed_at_ms`，`served_at_ms` 为节点实际回答时间。两者为 UTC Unix 毫秒，要求差值在 0 到 120000 之间。接收端另验本地时差和请求时长。时间异常或传输超时拒用，禁止重新盖时间戳延长有效期。
3. 先处理持久事故。明确 `DEEP_REORG_HALTED` 必须 blocked。核心数据文件系统只读时，将受影响的组件标为 failed，保留高度，整体 blocked。若无优先级更高的深度重组事故，使用 `incident=DATA_READ_ONLY`。两种阻断均禁止认证正在挖矿。事故检测未知时不能 ready。生命周期 `BLOCKED`、未完成恢复、`SNAPSHOT_INCOMPLETE` → blocked。默认保留 `DEGRADED`，仅当唯一未通过项是 Bitcoin 就绪检查且没有其他明确故障时，才按超时显示 unknown，或按预热、前台高度差分别显示 starting、syncing。使用独立进度时还需当轮生命周期的 `bitcoin_wait` 与其吻合。
4. `UNCONFIGURED` → unconfigured，`ACTIVATION_REQUIRED` → activation_required，`READY_TO_START` → not_running，只有全停回执与新鲜清单一致才返回 stopped。保留 Bitcoin 时使用 not_running，组件行展示 Bitcoin 实况。`PREPARATION_REQUIRED` 与 `STARTING` 按当前证据显示 starting 或 syncing。
5. `AWAITING_PEERS` 根据 membership 原因区分 SEED_REQUIRED、WAITING_FOR_PEERS 和 SYNCING。前两者用 awaiting_peers，第三种用 syncing，无法确认原因用 unknown。已确认的 FIRST_NODE 即使零连接也可正常入网，不能用 peer 数量覆盖工具判断。
6. 仅当生命周期 READY、事故检查正常、入网为 CONNECTED 或 FIRST_NODE、四个组件均就绪且 BH 与 Indexer 的 consensus_ready 都为 true 时投影 ready。证据矛盾时回到 unknown 或有明确证据的同步状态。Bitcoin 的历史验证和交易索引进度独立判断。
7. 返回权限只能缩小。缺少 mining.read 时完全省略 mining，不能透过别名、错误详情或额外接口取得。已授权但未知时返回 UNKNOWN 和 null。ACTIVE 要求工作核对成功并且 work_available=true。

| 评审输入 | 应看到的结论 |
| --- | --- |
| [普通节点](../contracts/examples/ready.json) | 可用，历史验证仍在进行，看不到挖矿字段 |
| [网络首节点](../contracts/examples/mining.json) | 已确认首节点，额外授权可见实际工作 |
| [高度已追平](../contracts/examples/syncing.json) | Indexer 共识未就绪，链仍在等待 |
| [等待 Seed](../contracts/examples/waiting.json) | 指向同网入网配置，避免反复重启 |
| [严重事故](../contracts/examples/blocked.json) | 停止自动操作，保留现场 |
| [已确认全停](../contracts/examples/stopped.json) | 主机管理入口仍在线 |

Schema 约束响应结构与部分跨字段不变量。授权来源、时间差、链上真实性、停机回执和采样代次必须由服务检查。失联、授权撤销与超时属于请求结果，不伪造一份空的 stopped 快照。

## 错误与后续任务

错误体仅返回稳定代码、关联 ID 和重试属性，例如 `{"code":"OBSERVATION_STALE","request_id":"req_demo","retryable":true}`。受权的同一连接可额外显示末次成功时间。401 要求登录，403 授权拒绝，跨主体 ID 统一 404，409 绑定变化、协议不兼容或计划冲突，410 申请过期，429 按 Retry-After 退避，502 上游格式无效，503 校验服务或观测不可用，504 联系超时。TLS 层失败可能没有 HTTP 响应，禁止据此声称授权已撤销。

以下是后续写操作的保留设计，**首版不注册这些路由**。在已授权连接下 `POST /plans` 只接收枚举动作与类型化参数，返回计划 ID、状态代次、影响和有效期。`POST /operations` 提交计划 ID、明确确认和 `Idempotency-Key`。按主体、节点、动作和键绑定参数摘要，重试同一内容返回原任务，换参数返回冲突。202 返回 `operation_id`，断线后以原键或 `GET /operations/{id}` 查询。任务状态为 queued、running、succeeded、failed、needs_review 或 cancelled。执行中未确认结果进入对账，具体完成条件见[任务设计](architecture.md)。
