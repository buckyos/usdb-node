# 交付与验证

[返回首页](../README.md) · [产品设计](product.md) · [架构](architecture.md) · [授权](authorization.md)

## 设计依据

以下链接固定到本次核对的源码。源码中存在的能力要在目标发布包、运行时与实际 OOD 上再次验证。当前仓库没有发布二进制、执行部署或访问真实节点的前提。

| 工程 | 可复用的事实与限制 |
| --- | --- |
| USDB [CLI](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_node.py#L452-L468) 与[运行脚本](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/run_testnet_runtime.sh#L465-L484) | down 同时影响控制台和 monitor。入口独立、停机证据和并发控制需要补足 |
| [生命周期](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_node.py#L5598-L5628)、[观测](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/doc/handbook/node/observations.md)、[入网](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/usdb_peers.py#L96-L108) | 优先消费机器可读数据。状态、进度和入网使用各自的枚举。首节点单独判断 |
| [现有 Web](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/web/usdb-console-app/src/App.tsx)、[服务路由](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/src/btc/usdb-control-plane/src/server.rs#L202-L275)、[监控导出](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/scripts/tools/control_plane_monitor.py#L37-L83) | 现有界面还有通知、钱包和开发入口。私有快照与令牌同目录，不能直接挂载给远端 App |
| [网络包](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/docker/networks/testnet-v1/network.json)、[安装要求](https://github.com/buckyos/usdb/blob/f2b9f97c22ecc849263a898ef3ecff417b6b5572/doc/handbook/node/requirements.md) | 示例网络为 USDB testnet-v1，使用 Bitcoin 主网数据。普通全新节点按该版本要求至少 32 GB 有效内存，文件系统总量与可用空间各 1.5 TiB，Ord 额外 300 GiB。接入已有节点的 OOD 无需重复预留链盘 |
| BuckyOS [脚本应用](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/sdk/zh_CN/app-script-host.md) 和[登录校验](https://github.com/buckyos/buckyos/blob/fb5722560c6448f4cc008a55a297d70d667976cd/sdk/zh_CN/app-port-existing.md#L219-L245) | 候选为 TypeScript 脚本 PIKG。网关及实例端口都需验证身份。优先验证标准容器 Worker，Lite 与原生脚本另测 |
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

**[M1 工程实现](m1.md)** 已打通采集、只读服务和控制台。版本适配器逐一对照[六份输出](../contracts/examples/)，覆盖停机、权限、不可观测和网络身份冲突的负例。实机故障路径已联调，健康节点、恢复流程与分账号常驻部署待验收。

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

### 验证范围

| 对象 | 验收内容 | 当前证据 |
| --- | --- | --- |
| 状态契约 | 正例、错误授权、事故覆盖、未就绪、停机、额外字段 | [离线样例测试](../tests/test_contract.py)，不验证真实数据采集 |
| 页面流程 | 配对、等待、就绪、失联、撤权、模式切换 | [离线原型](prototype/index.html)及[浏览器测试](../tests/test_prototype.py)，无真实授权或主机操作 |
| 本机控制台 | 登录、重放、Host 与 Origin、会话、错误时清空页面、刷新不重复执行采集 | [本机集成测试](../tests/test_local.py)使用真实服务和模拟工具包，[运行截图](m1-overview.png)使用合成观测 |
| 采集器 | 只读调用、监控回退、超时、非零退出码、配置与网络变更、停机、过期 | [采集与投影测试](../tests/test_projection.py)。全停回执仅有合成样例 |
| 主机隔离 | 关闭旧控制台、禁用监控、Docker 故障与分账号访问 | systemd 模板在临时路径替换安装目录后通过静态校验，尚未在独立主机安装运行 |
| 身份与撤销 | 未登录、伪造主体、跨实例、错误网络、重复认领、证书过期、吊销、离线移除、访问范围变化 | 未测 |
| BuckyOS | 密钥存储、受限出站、TLS 信任根、网关与直连、iframe、升级、重装、断网恢复 | 未测 |
| 运维和恢复 | CLI 冲突、任务提交前后崩溃、停机写盘、保留 Bitcoin、授权库备份恢复 | 未测 |
| 平台托管 | 多组件冷装、单写者、资源变更、停止、保留数据重装、诊断及恢复 | 待平台能力和独立验证 |

评审时优先决定私网可达性是否适合作为首版前提、密钥和用户授权的信任边界是否可接受、哪些旧控制台功能需要在退役前迁移。默认不移除任何现有入口。
