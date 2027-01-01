# 交付与验证

[返回首页](../README.md) · [产品设计](product.md) · [架构](architecture.md) · [授权](authorization.md)

## 设计依据

以下链接固定到本次核对的源码。目标发布包、运行时与实际 OOD 的验证结果按阶段记录。测试包仅用于私有部署。

| 工程 | 可复用的事实与限制 |
| --- | --- |
| USDB [CLI](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_node.py#L452-L468) 与[运行脚本](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/run_testnet_runtime.sh#L465-L484) | down 同时影响控制台和 monitor。入口独立、停机证据和并发控制需要补足 |
| [生命周期](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_node.py#L5598-L5628)、[观测](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/doc/handbook/node/observations.md)、[入网](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_peers.py#L96-L108) | 优先消费机器可读数据。状态、进度和入网使用各自的枚举。首节点单独判断 |
| [现有 Web](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/web/usdb-console-app/src/App.tsx)、[服务路由](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/src/btc/usdb-control-plane/src/server.rs#L202-L275)、[监控导出](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/control_plane_monitor.py#L37-L83) | 现有界面还有通知、钱包和开发入口。私有快照与令牌同目录，不能直接挂载给远端 App |
| [网络包](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/networks/testnet-v1/network.json)、[安装要求](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/doc/handbook/node/requirements.md) | 示例网络为 USDB testnet-v1，使用 Bitcoin 主网数据。普通全新节点按该版本要求至少 32 GB 有效内存，文件系统总量与可用空间各 1.5 TiB，Ord 额外 300 GiB。接入已有节点的 OOD 无需重复预留链盘 |
| BuckyOS [脚本应用](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/sdk/zh_CN/app-script-host.md) 和[登录校验](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/sdk/zh_CN/app-port-existing.md#L219-L245) | M2 使用标准容器 Worker 的 Python 脚本 PIKG。网关及实例端口都需验证身份。Lite 与原生脚本另测 |
| [镜像选择](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/src/kernel/node_daemon/src/app_loader.rs#L1273-L1289)、[启动](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/src/kernel/node_daemon/src/app_loader.rs#L1490-L1563)和[移除](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/src/kernel/node_daemon/src/app_loader.rs#L2778-L2790) | 此路径选取一个业务镜像。不能依赖强制移除容器完成链库写盘。[#981](https://github.com/buckyos/buckyos/issues/981) 是平台讨论，未假定未来采用某种清单格式 |

原型复用项目提供的 USDB 现有图标，与 [Explorer 的资源](https://github.com/buckyos/usdb-explorer/blob/ecb1c647a0665e2bf70b321115971fb1deecd3cc/frontend/overlay/public/assets/usdb/logo.png)相同。其余节点名称、用户、时间、进度和示意指纹均为模拟数据。

## 阶段与完成标准

| 阶段 | 在本仓库完成 | 外部依赖和通过条件 |
| --- | --- | --- |
| D0 评审 | 设计、合成契约样例、离线交互稿 | 可独立查阅。工具、授权和部署仍待实测 |
| M1 本机只读 | 先做采集适配器与有限状态映射，再做独立本地服务和共享 UI | USDB 工具包支持对应数据源。模拟和隔离主机结果一致。没有运行容器也能进页面，只读采集无业务副作用 |
| M2 已有节点接入 | 私网信任配置、双端配对、证书和撤销、BuckyOS App | 在独立 Zone 用标准 PIKG 冷安装验证，能读同一节点，撤销后不可再读，卸载 App 节点继续运行 |
| M3 本机管理 | 新装预检与向导、任务持久化、计划与确认，依次开放启停、升级及挖矿管理 | USDB 提供安全的非交互入口、宿主权限分工、停机回执和跨 CLI 操作互斥。验证恢复后才允许写入 |
| M4 受限远程操作 | 独立授权、操作确认和审计 | 满足主体证明或逐次本机批准条件，复用 M3 执行器。网络重置、删除、解除事故及私钥操作不开放 |
| 原生托管 | 一键安装、资源和生命周期适配，共用管理接口 | 可并行调研下列平台条件。与接入已有节点分别发布及验收 |

**[M1 工程实现](m1.md)** 已打通采集、只读服务和控制台。版本适配器逐一对照[六份输出](../contracts/examples/)，覆盖停机、权限、不可观测和网络身份冲突的负例。已在实机验证只读盘故障、普通节点首次同步及分账号常驻部署。完整同步、入网和故障盘恢复仍待验收。

注意 [node kit 的文件探测](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_mining.py#L114-L145)。运维账号无权读取事故标记时，状态采集可能通过临时只读 Docker 容器获取证据。采集由主机定时执行，网页请求只能取结果。验收时区分一次性探测和业务容器变更。禁止启动任何探测容器的环境暂不适用当前采集器。

## 平台原生托管的准入条件

- 一个逻辑 App 的多个受管组件能私有发现、分阶段拉起和协调停止。支持一次性准备任务、可选 Ord 和单一控制器。无需挂载宿主机 Docker socket 或启动特权嵌套 Docker。
- 可为设备选择有稳定身份的数据盘并独占写入，预留 OOD 及其他服务内存，按节点同步阶段调整资源。升级和重新调度不产生第二个写入者。
- 区分 Web 管理端、私有服务 RPC、公开 P2P。按包声明验证实际 TCP/UDP 端口、冲突与可达性。testnet-v1 默认 USDB P2P 为 31303/TCP 和 UDP。
- 停止、升级、设备关机和卸载都能等待状态提交。长时间写盘有进度与阻断提示，不得因通用 App 超时强制删除。按组件故障做恢复，不重置数据。
- 原子选择整套兼容发布，分别验收版本切换与数据恢复。保留卸载、恢复重装和明确删除在独立测试数据上验证。包安装成功、服务已监听、用户能访问和节点可用分别记录。

## 验收记录

**本地验证**使用上表 USDB 源码和 testnet-v1 网络包生成隔离工具包，采用合成发布清单和镜像引用。通过真实 CLI、采集器、HTTP 服务和 Chromium 核对了未配置和配置阻断两条路径。另用上游 monitor 转换函数处理合成就绪输入，与 v1 样例一致。

### 2026-12-29 实机联调

使用 Debian 13、Python 3.13、已安装的 [testnet-v1-r27](https://github.com/buckyos/usdb/releases/tag/usdb-testnet-v1-r27) 和 x86_64 Linux musl 构建。节点工具清单 SHA-256 为 `59f63c62236b65c8d3b19932e4149e396cc13893749624a8b70560429a85db7b`。先验证 `4f9f21b`，随后用包含只读检测的工作区构建复测。以下记录仅反映当次主机环境。

- 以运维账号在临时内存目录启动两个限时 user systemd 单元。管理服务的挂载命名空间隐藏 Docker socket、用户主目录和链数据盘。仅绑定回环，通过 SSH 隧道与 Chromium 验证首页、窄屏导航、登录、刷新和退出。未认证请求和退出后取快照均返回 401。多次刷新复用同一次观测。停止采集后，页面在原始样本满 120 秒时隐藏旧高度。
- 分别用 `--once --progress monitor` 和 `--once --progress cli` 采样，单次约 1.2 秒和 3.6 秒。两条路径都能读取 r27 的 v3 生命周期、v1 服务观测和对应进度。未升级工具包或重新启动节点。结束时临时单元、端口与测试目录均已清理，原节点的配置文件元数据保持不变。
- 现场的 ext4 数据盘报告 `rw,emergency_ro`，部分容器在重启，链 RPC 仍能读取旧高度。原始 CLI 报告 DEGRADED，原页面把 USDB 链标为已就绪。复测时两条采集路径都返回 `blocked` 与 `DATA_READ_ONLY`，受影响的组件不再显示就绪，保留可读高度。指定 `--mining` 的独立采样显示 UNKNOWN。故障原因与恢复后的出块、共识、首节点状态尚未验证。
- BuckyOS OOD 的安装标识为 `release 0.7.1+build261228`。局域网直连 M1 端口被拒绝，符合回环限制。未登记或安装 PIKG，应用身份、配对和撤销仍属 M2。

### 2026-12-29 独立测试节点与 OOD 联调

在 Ubuntu 26.04.1 虚拟机上安装同一份 r27 工具包，使用 Docker 29.1.3、Compose 2.40.3 和 `18f0757` 的 Linux musl 构建。新建独立的 testnet-v1 普通全节点，未启用挖矿和 Ord。以下是首次同步阶段的观测。

- 节点工具和采集器由管理员运行。采集器清空 Linux capability 集合，仍能查询 Docker，需按高权限服务保护。Web 使用独立的无登录账号，仅读取脱敏快照，实测无法读取采集身份、节点配置、P2P 私钥或 Docker socket。Web 服务的挂载命名空间还隐藏了数据盘。
- 虚拟机动态回收 100 MiB 后，超过 r27 的 16 MiB 资源漂移容差。CLI 返回 `BLOCKED`，控制台隐藏组件高度，快照导入继续，随后控制器在切换预算时退出。等 Core 校验并激活高度 935000 的快照后正常停机，按 32 GB 有效容量重算自动预算，将虚拟机最低内存调至 32 GiB。恢复时保留原身份和快照，进入 `overlap` 阶段。内存预算和虚拟机保底值使用不同单位。
- 资源切换期间采集器检测到 `GENERATION_CHANGED`，拒绝合并不同代的观测，下一次采样自动恢复。使用 monitor 和 CLI 分别采样约 0.6 秒和 3.4 秒，均报告 `syncing`。Bitcoin 前台和后台验证高度分开核对，余额历史导入的 UTXO 数量未显示为区块高度。索引仍待共识就绪，尚未验证 USDB 入网。
- 余额历史扫描期间，Docker 探测 28010 端口超时后标记 `unhealthy`。实测 TCP 连接被拒绝，进程无重启，扫描计数持续增加。r27 的[服务启动顺序](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/src/btc/balance-history/src/runtime.rs#L134-L159)要求先完成原生导入，再启动 RPC。应同时检查导入进度和错误，导入后再验证端口及共识状态。
- OOD 主机直连管理端口被拒绝。经临时 SSH 回环转发，OOD 上的 HTTP 客户端与开发机 Chromium 读到相同观测时间和 Bitcoin 高度。未登录、票据重放和退出后访问均返回 401，登录后只能读取 `node.read`，提交操作返回 404。独立重启管理服务后，旧会话和未使用的旧票据均失效，新票据可重新登录。业务容器 ID、采集器和节点服务 PID、节点配置及身份均未改变。测试结束后关闭隧道。尚未安装 PIKG 或验证 BuckyOS 应用身份与配对。

### M2.1 与 M2.2 独立接入验证

[部署指南](m2.md)覆盖标准 Worker、登录校验、私网策略、审批、撤销和恢复。当前工程使用一个脚本子包和无 Docker 权限的独立 Linux 读取服务。M1 的状态采集、回环登录和 Web 服务可以继续独立运行。

- 官方 CLI 0.7.235 完成 `pikg build`、`pack` 和 `info`。Cookbook 核对脚本子包、身份和空权限清单。测试包未做作者签名，未发布。
- 在测试 OOD 的同版本临时 Worker 中实测应用启动和到本机 verify-hub 的请求。直接 IP 请求被拒绝，缺失或无效会话无法取到私有数据。该测试手动提供实例元数据，只验证负例。
- 在同一 OOD 用明确标记的隔离测试身份两次走通私网认领、Linux 本机比对审批、mTLS 激活、读取正在同步的节点及节点侧撤销。两次都只授予 `node.read`，原证书撤销后分别收到 `GRANT_INVALID`。已检查没有遗留有效授权。原管理服务、采集器 PID 和四个业务容器 ID 未改变。
- 浏览器回归通过模拟的 verify-hub 连接真实临时读服务，包含 320、390 和 1200 像素宽度的检查。见[移动入口](m2-intro.png)、[核对邀请](m2-review.png)、[只读概览](m2-overview.png)。图中使用合成观测。
- 随后使用官方 CLI 在测试 Zone 安装标准 PIKG 0.2.0，以实例所有者登录并配对独立节点。下列 M2.3 验收从这个已绑定的实例开始。

### 2026-12-30 M2.3 已有节点接入验收

标准容器 Worker 与独立 Linux 测试节点的只读接入通过。使用 BuckyOS CLI 0.7.235 和 USDBNode `83ffd5d`。在 OOD 上用独立 Chromium 登录真实 Desktop，经本机 HTTPS 网关和“所有应用”打开实例。域名仅在测试浏览器内解析至本机，启用 TLS 校验。未测试公网解析、平台原生托管、删除数据、主机重启或节点写操作。

| 步骤 | 实机证据 |
| --- | --- |
| 登录与边界 | Desktop 通过 SSO 回调打开 iframe，实例会话、连接列表和快照均返回 200。升级前及重装后，未登录访问网关 API 均返回 302，直连 Worker 的 IP Host 返回 403，改用正确 Host 且无会话返回 401。直连首页可加载公共静态页面。 |
| 失联与恢复 | 仅暂停独立配对服务 34 秒。原窗口两次读取快照返回 503，旧概览和高度消失，显示连接错误。恢复后 7 秒同一窗口自动取得 200，无需重新配对。此项模拟端点不可达，未改变主机网络策略。 |
| 升级 | 私有 0.2.1 只调整版本，两个包内的脚本归档 SHA-256 相同。预检为 `UPGRADE`，无新增权限。Worker 容器更换后核对版本、包摘要、原申请和客户端公钥，再从 Desktop 打开，原绑定可读。 |
| 撤销 | 在节点端撤销原授权。下一次快照返回 403，页面清空概览并显示授权失效。App 将记录标为 `revoked`，移除私钥、证书及领取凭据。 |
| 保留卸载 | 官方 `app uninstall --data retain` 报告成功。原 Worker 容器消失，监听端口关闭，已撤销记录仍为 0600，文件摘要不变。此时节点端无有效授权。 |
| 重装与配对 | 用同一 0.2.1 包按 `FRESH_INSTALL` 安装，旧记录仍显示已撤销。新邀请经 iframe 认领，在节点核对请求指纹、公钥、主体、网络、范围和期限，再批准。新密钥与旧密钥不同，重开应用可读，最终只有一条有效的 `node.read`。 |
| 页面与数据 | 538 × 346 的 iframe 内四个页签可用，无横向溢出。挖矿页提示未开通，响应不含挖矿字段。快照为 `no-store`，与主机同一观测时间的 Bitcoin、余额历史、索引高度分别为 982246、969960、969952。失焦后清空敏感视图和请求凭据，返回后重新验证。 |
| 节点独立性 | 验收前、卸载期间与验收后，四个业务容器 ID、本机管理服务和采集器 PID 均一致，索引继续推进。节点仍在同步，未验证出块或共识就绪。配对服务保持原有手动启动策略。 |

本次**在卸载前主动撤销**并等待 App 确认。保留数据卸载本身没有替用户撤销节点授权的保证。重装操作见[部署指南](m2.md)。

### 同期 Bitcoin 采样异常

在额外 RPC 对照开始前取固定窗口（2026-12-29 20:55 至 12-30 02:55 UTC，左闭右开），从节点监控库按 Bitcoin 探测的 `started_at_ms` 去重。共 720 次，489 次 `ok`、12 次 `not_ready`、219 次 `timeout`（30.4%）。超时中 206 次只发起两次 RPC，含一次重试。成功和超时的耗时中位数分别为 1.72 秒和 12.18 秒。

- r27 的 `bitcoin_assumeutxo.py` 首先请求 `getblockchaininfo`，单次上限 8 秒，整轮共用 12 秒，最多重试一次。监控超时时原始进度已为 `UNAVAILABLE`、高度为空且 `rpc_available=false`。[采集器](../collector/projection.py)将其投影为 `unknown`。同一节点下一次有效观测可恢复显示。仅落后链头的样本仍有高度并显示同步中。
- 02:57:59 UTC 的监控探测超时，同周期容器内独立 RPC 耗时 13.23 秒，返回高度和区块头均为 982243，初始下载标记为假。期间有多条 Core 查询同时等待，容器未重启，未观察到 OOM 击杀。
- 独立 RPC 对照结束后，03:21:15、03:21:57、03:22:39 UTC 开始的 Docker 健康检查连续三次在 `getblockchaininfo` 重试后超时，分别耗时 12006、12005、12006 毫秒。03:23:21 UTC 的下一次检查只耗时 15 毫秒即成功。监控和 Docker 健康检查共用同一状态脚本，二者可同时受延迟影响。
- AssumeUTXO 前台已追到 982246，后台验证推进至 624578。慢查询期间观察到 Core 消息线程等待文件缺页，容器内存使用接近 7.51 GiB 上限。按每次探测首次出现的资源样本统计，超时组的容器 I/O 完全停顿压力（`io_psi_full_avg10`）中位数为 32.27%，成功组为 20.13%。这些迹象支持继续调查后台验证和 I/O 竞争，尚不能确定具体锁、缓存或存储瓶颈。

建议在后台验证完成后复测同口径的超时率。后续优先在工具包区分采样超时、启动和同步，记录失败方法与耗时。若展示历史高度，应单独标明观测时间，不作为当前就绪证据。本轮未调整资源或探测参数。

### 2027-01-01 管理入口和连续刷新

- **0.2.6 已实机验收**。在标准 OOD 上通过[单命令部署](ood-delivery.md)保留原实例从 0.2.5 升级。第一次平台回读已通过，验收器漏识别 Desktop 的 `#bfp` 窗口标识。修正后只执行 `verify`，回执为 `verified` 和 `write=none`。原绑定返回 v5、四项高度、磁盘面板和 `node.read`，响应未包含挖矿信息。两次自动刷新概览连续可用，普通面板和 Desktop 注销、浏览器退出、临时目录清理均已核实。
- **0.2.7 候选仅本地通过**。窗口失焦不再隐藏页面，替代上面 M2.3 记录的旧交互。真实前端与模拟网关覆盖首次引导、断点继续审批、自动进概览、右上角设置、切换时延迟响应、浏览器禁止偏好存储、撤权与临时 HTTP 登录退出。多条绑定使用合成列表，私有包的端点限制保持不变。真实登录、部署升级与同机接入需分别验证。
- 本地 `make test` 配置 r31 隔离工具包、Playwright 与 Chromium，6 项 Rust、12 项 JavaScript 和 80 项 Python 测试通过。用合成 Desktop 另测 0.2.6 的旧版入口和默认节点离线时切换到验收目标。未重装实际应用或更改真实绑定。

### 2027-01-01 桌面图标和显示名

0.2.8 候选在 OOD 上使用合成配置通过离线构建、打包、信息读取和交付检查。包内 `presentation.links.app_icon_url` 嵌入[定稿 SVG](../assets/app-icons/svg/usdb-node.svg)，Desktop 在应用启动前即可获取。桌面、标签页和控制台统一显示 USDB Node。包名、实例标识、权限和协议头保持不变。本轮没有安装或修改现有绑定。

### 验证范围

| 对象 | 验收内容 | 当前证据 |
| --- | --- | --- |
| 状态契约 | 正例、错误授权、事故覆盖、未就绪、停机、额外字段 | [离线样例测试](../tests/test_contract.py)，不验证真实数据采集 |
| 页面流程 | 配对、等待、就绪、失联、撤权、模式切换 | [离线原型](prototype/index.html)及[浏览器测试](../tests/test_prototype.py)，无真实授权或主机操作 |
| 本机控制台 | 登录、重放、Host 与 Origin、会话、错误时清空页面、刷新不重复执行采集 | [本机集成测试](../tests/test_local.py)使用真实服务和模拟工具包，[运行截图](m1-overview.png)使用合成观测 |
| 采集器 | 只读调用、监控回退、超时、非零退出码、配置与网络变更、停机、过期 | [采集与投影测试](../tests/test_projection.py)。全停回执仅有合成样例 |
| 主机隔离 | 关闭旧控制台、禁用监控、Docker 故障与分账号访问 | 已在独立主机使用调整后的 systemd 模板验证分账号运行和管理服务独立重启。旧控制台停用、监控中断及 Docker 故障待实测 |
| 身份与撤销 | 未登录、伪造主体、跨实例、错误网络、重复认领、证书过期、吊销、离线移除、访问范围变化 | [配对测试](../tests/test_pairing.py)覆盖并发、授权到期、重启、网络绑定、领取重试和撤销。实机验证隔离 Worker 跨机读取及撤销 |
| BuckyOS | 密钥存储、受限出站、TLS 信任根、网关与直连、iframe、升级、重装、断网恢复 | [认证及页面测试](../tests/test_buckyos.py)、[打包校验](../tests/test_worker_package.py)。M2.3 已验证标准 Worker 的私有安装、端点失联恢复、升级、保留卸载和重新配对 |
| 运维和恢复 | CLI 冲突、任务提交前后崩溃、停机写盘、保留 Bitcoin、授权库备份恢复 | 未测 |
| 平台托管 | 多组件冷装、单写者、资源变更、停止、保留数据重装、诊断及恢复 | 待平台能力和独立验证 |

评审时优先决定私网可达性是否适合作为首版前提、密钥和用户授权的信任边界是否可接受、哪些旧控制台功能需要在退役前迁移。默认不移除任何现有入口。
