# USDB Node

USDB Node 是面向 USDB 节点所有者和运维人员的私有管理控制台。打开首页，用户应能判断节点能否使用、还在等什么，以及接下来由谁处理。Linux 用户保留现有 `usdb-node` 命令行入口。

**M1 已有可从源码运行的 Linux 本机只读控制台。** [启动与验证](docs/m1.md) 介绍采集器、本机登录、SSH 隧道和分账号运行。管理服务命令为 `usdbnode`，已有节点工具仍叫 `usdb-node`。[M2 已支持通过标准 BuckyOS Worker 接入已有节点](docs/m2.md)，包含一次性邀请、本机审批、双向 TLS 和撤销。原生托管和节点写操作保留在后续阶段。

在可信测试网，可为 App [单独登记一个 HTTP 节点](docs/m2.md#临时-http-节点)。由节点的 [`usdb` 账号取票](docs/m1.md#操作员取票)，再从首次接入页或右上角“节点设置”进入临时只读会话。长期配对继续使用双向 TLS。

BuckyOS 新用户从[安装与接入指引](docs/product.md#首次打开)开始。已有配对直接进入概览，添加、切换和撤销都在右上角的节点设置中。

![M1 实际控制台，使用合成节点观测](docs/m1-overview.png)

## 部署路线

将私有包安装到 BuckyOS Desktop 时，可使用[单命令安装与验收](docs/ood-delivery.md)。用户在自己的终端确认写入，运维人员通过脱敏回执核对版本、页面和注销结果。

下表描述目标行为，阶段进度见[交付与验证](docs/delivery.md)。

| 使用方式 | 节点与数据由谁管理 | 首次打开 | 停用或卸载界面 |
| --- | --- | --- | --- |
| Linux 独立部署 | 节点主机上的 USDB 工具包 | 识别已有节点或预检新主机 | 节点继续运行 |
| BuckyOS 接入已有节点 | 原主机继续管理，可以与 OOD 同机或分离 | 接受节点邀请，核对双方身份，首版只读 | 断开管理连接，保留节点 |
| BuckyOS 原生部署 | 平台负责应用实例和资源，USDB 负责节点启动条件与数据安全 | 从应用商店安装整套节点，选择存储并确认计划 | 停止托管工作负载前安全写盘，默认保留数据 |

后两项是同一款 BuckyOS App 的两种用法。原生部署依赖[平台多组件应用支持](https://github.com/buckyos/buckyos/issues/981)，不阻塞前两项。公开区块查询、公共 RPC 和水龙头由 [USDB Explorer](https://github.com/buckyos/usdb-explorer) 独立提供。

## 评审入口

下载仓库后在浏览器直接打开 [交互原型](docs/prototype/index.html)。它使用模拟数据，没有网络请求，不接收真实凭据。点击“重新体验”走一遍配对流程，再用顶部场景选择器比较等待入网、已就绪和失联。在“连接与授权”中体验在线撤销与离线移除的区别。

也可直接查看[原型截图](docs/prototype/overview.png)。实际应用的[接入入口](docs/m2-intro.png)、[指纹核对](docs/m2-review.png)和[授权概览](docs/m2-overview.png)使用合成数据截图。

1. [产品设计](docs/product.md) 说明用户任务、页面、状态优先级、操作文案与验收条件。
2. [管理服务架构](docs/architecture.md) 说明组件职责、现有工具复用、进程生命周期、写操作和故障恢复。
3. [配对与授权](docs/authorization.md) 说明信任边界、私网通信、双端确认、密钥与撤销。
4. [管理接口](docs/api.md) 说明只读契约、状态映射和后续操作协议，附 [JSON Schema](contracts/snapshot.schema.json) 与 [样例](contracts/examples/)。
5. [交付与验证](docs/delivery.md) 列出源码基线、跨仓库改动、阶段边界和验证清单。

## 第一个可验收版本

用一台已有 Linux 节点，先在本机读取脱敏状态，再让一个经授权的 BuckyOS 用户看到同一结论。即便关闭旧控制台、断开管理连接、撤销授权或卸载接入 App，也不改变节点身份、链数据和挖矿配置。安装向导、节点写操作和原生多容器交付分别验收。

在 Linux 安装 Rust、Node.js、Python 及[测试依赖](docs/m1.md#验证)后运行下列命令。测试不需要连接节点或克隆其他仓库。

```sh
make test
```
