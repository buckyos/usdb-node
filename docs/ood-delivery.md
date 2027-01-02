# OOD 单命令安装与验收

以下配置以 0.2.9 候选版本为例。0.2.5 → 0.2.6 的实机验证使用旧版连接列表。

适用于有 Desktop 的 Linux OOD 和私有 USDB Node PIKG。运维人员先准备并核对安装目标，用户只需在自己的终端运行一条命令。脚本会执行普通登录、写入前的独立密码确认、状态回读、隔离浏览器验收和清理。只支持单个实例、空权限、保留数据的安装或升级。不会上架、分享、重建配对、申请矿工权限或启停节点。

## 运维准备

1. 按 [M2 打包说明](m2.md#2-生成私有测试包) 完成构建、打包和离线 `check`。核对目标机 SSH 主机密钥、Zone、账号、实例、来源版本、作者签名和包摘要。确认 CLI、Node.js 24、SDK、Chromium 和 Playwright 均为可信的 OOD 本机工具，浏览器能用正常证书访问本机 Desktop。
2. 在 OOD 上建立仅运行账号可访问的工作目录，例如 `~/usdbnode-delivery`，权限 `0700`。将 [deploy/buckyos](../deploy/buckyos) 中的 `deploy-usdbnode`、`delivery.mjs`、`desktop.mjs`、`workflow.mjs` 放在这里。将审阅过的 Cookbook [pikg-delivery](https://github.com/buckyos/buckyos-app-cookbook/tree/6e10fdf86d9f47b79692d3393bfa522c940c04ff/tools/pikg-delivery) 目录作为同级子目录 `pikg-delivery/`。核对传输前后摘要，入口脚本使用 `0700`。脚本使用该版本的 `sessionFor` 和 `deliver`，更新 Cookbook 时需回归验证。
3. 将本次构建目录放到工作目录下。以下合成样例使用 `candidate/delivery.json` 与 `candidate/dapp_dist/usdbnode-0.2.9.pikg`。以 `umask 077` 创建私有的 `.usdbnode/target.json`，只填写复核过的值。不要提交该目录、包或回执。

```json
{
  "candidate": "candidate",
  "intent": "upgrade",
  "zone": "alice.example.test",
  "owner": "alice",
  "version": "0.2.9",
  "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "previous": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "signer": null,
  "paired": {
    "nodeId": "node_00000000000000000000000000000000",
    "chainId": 202610030
  }
}
```

- `previous` 是本机网关当前部署的 PIKG 摘要，必须与已核验的旧包一致。`sha256` 为新包摘要。两者都用不带前缀的 64 位小写十六进制。未签名的私有测试包明确填 `signer: null`，签名包填写核验过的签名者 DID。
- 首装将 `intent` 设为 `install`，`previous` 和 `paired` 设为 `null`。升级时填写预先核对过的已有只读连接身份。设置 `paired: null` 仅验证 Desktop 和应用入口，不验证配对数据、磁盘或刷新。
- `./deploy-usdbnode check` 校验实际包、网关实例、摘要和 HTTPS 登录页，不登录、不提交。交接前另在开发机运行 `node tests/ood-delivery.test.mjs`，覆盖模拟取消、拒绝、未知结果、清理失败与只读复核。与用户核对权限、预计中断、安装范围及保留项。

开发机完成 `make app-build` 后，可将 `USDBNODE_PLAYWRIGHT_MODULE` 设为 Playwright 的 `index.mjs` 路径，按需用 `USDBNODE_TEST_CHROMIUM` 指向 Chromium，再执行 `node tests/ood-desktop.test.mjs`。测试使用内存中的模拟 Desktop 和真实应用前端，验证带 `#bfp` 窗口标识的首页、只读权限、磁盘面板和两次刷新。未配置 Playwright 时跳过此项。

## 用户操作

以下示例使用预先核验的 SSH 别名 `ood`。运维人员交接时替换为实际目的地和工作目录。首装使用 `install`，升级使用 `upgrade`，命令必须与目标配置一致。

```bash
ssh -t -o StrictHostKeyChecking=yes -o ForwardAgent=no ood '~/usdbnode-delivery/deploy-usdbnode upgrade'
```

仅在自己的交互终端按提示输入该 Zone 的 BuckyOS Desktop 密码。首次隐藏输入用于全新的 Desktop 上下文和普通控制面板会话。通过预检后，实际提交前在原终端再次输入同一账号的密码。保留窗口到脚本自行结束。只告知运维人员已确认、已取消或失败阶段，勿发送密码、凭据或完整终端输出。

## 结果、故障与清理

运维人员可随时在同机工作目录执行 `./deploy-usdbnode receipt`。核对本次运行编号、时间、目标版本和阶段，避免误读旧记录。回执只包含执行状态、固定错误码、计数和清理标志。普通用户登录和写入确认由 Cookbook 密码模式处理。写入确认使用短期管理员令牌，申请期限 180 秒，按期失效。脚本不会向操作者以外的进程提供可复用的管理员登录入口。

- `write=unknown` 可能仍在等二次确认，也可能已提交但未收到回复。先检查原终端和网关部署摘要。不要重新提交。脚本用文件锁防止同时运行，并为每个目标摘要保存尝试标记。只有在确认从未提交并重新核对目标后，才由运维人员归档对应尝试标记。
- `write=submitted` 表示提交已获响应。`running=true` 要求 CLI 确认实例、运行版本、部署摘要及权限，网关路由和 AppDoc 也要匹配。若新版本已生效而验收中断，使用同一终端命令把 `upgrade` 换为 `verify`，只回读和验收，不再次提交。新验证会生成独立运行编号并更新最近回执。
- `desktop=true` 表示真实 Desktop 内已打开应用入口。验收器兼容旧版连接列表和新版直达概览。新版先在节点设置定位测试目标，再核对完整快照身份，避免将默认节点误计为目标。配置 `paired` 时，还要求指定节点的 v5 快照可用、无挖矿字段、权限为 `node.read`、维护页磁盘面板可见、挖矿页提示未授权，且两次自动刷新均未退回授权页。登录和读取会更新应用正常的会话与最近访问时间。
- `loggedOut`、`desktopLoggedOut`、`browserClosed`、`tempRemoved` 分别记录普通控制面板会话注销、独立浏览器会话注销、浏览器关闭和临时目录移除。只有 `verified` 且四项都为真才确认全部通过。缺失、空值、强制中断或清理失败时，应逐项核对。服务器端注销需要独立回读，不能从文件已删除推断。
