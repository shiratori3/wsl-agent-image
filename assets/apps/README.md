# WSL Agent Image 应用制品

Agent 和 Full 使用 [OpenCode 2.6.7 Linux x64](https://github.com/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-x64.tar.gz)（[MIT](https://github.com/anomalyco/opencode/blob/v2.6.7/LICENSE)），归档 SHA-256 为 `528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217`。预取和装配共用 `provision.py` 与 `lib/app_inputs.py` 中的锁。两文件均绑定 Full 运行层配方，换版后须重新生成并校验运行层。

以下输入对应当前源码，Debian 13 和 Ubuntu 24.04 候选共用应用清单和离线装配流程。独立版 pnpm 11.15.1 动态加载 `libatomic.so.1`，Noble 基础归档不带该库，因此 Ubuntu 系统锁显式包含 `libatomic1`。更新应用时须在各目标中复查动态链接和命令实际运行结果，不能将 Debian 上的结果视作 Ubuntu 已通过。

按[锁定复现流程](../../BUILD.md#执行构建)构建时，Linux 应用输入由构建器准备。完整包还需预备对应的 Windows Zed 便携 ZIP；[手工 `--inputs` 流程](../../BUILD.md#构建和封包)则需自备完整输入。构建器在一次性 Debian 13 amd64 环境中以无特权用户调用 [`lib/app_inputs.py`](../../lib/app_inputs.py)，联网获取固定输入并运行 npm 依赖安装脚本。它不会从已登录的 WSL 或个人 home 复制配置。目标 RootFS 中的 [`provision.py`](provision.py) 只做离线装配，不下载、不运行应用安装器、不启动服务。

## 1. 固定 Linux 制品

`provision.py` 的 `FILES` 定义 18 个输入文件。构建器按 `UPSTREAM_SHA256` 校验 12 个固定上游制品，原样复制，不重新打包。其余六个输入为两个 Git bundle、npm 安装闭包、Better Paseo 运行时、模型归档和许可归档。构建器最后生成 `SHA256SUMS`，装配时复核清单、固定摘要与版本，失败则中止。清单不是签名；固定版本和依赖不保证本地编译、归档时间等逐字节相同。

默认工具链是 mise 的 Node 22.23.1 和 pnpm 11.15.1；Paseo 使用 Node 22。DSH 命令通过独立的 `~/.local/lib/dsh/node/bin/node` 使用 Node 24.22.2，只修改 DSH 自身及其子进程的 `PATH`，不修改交互终端的默认 Node。Paseo 以 generic ACP 启动 `dsh --profile acp`，默认关闭 dictation 与 voiceMode。RTK 的程序、`LICENSE` 与 `LICENSE-ENGINE` 均从同一份已校验发行归档安装到 `~/.local/libexec/rtk/`，不使用 OSS 或 proxy 变体替代。

### Better Paseo

两个产品的 Full 预装 [Better Paseo 1.12.0](https://paseo.sh/plugins/roundreddot/better-paseo)，出厂关闭，提供 Tasks 看板、紧凑时间线与代码高亮。客户端和守护进程均要求 Paseo `>=0.20.0`。固定 [Git 提交](https://github.com/RoundRedDot/better-paseo/tree/85f2cca528d281c00c7e39e11c1b0c07668a0817)，codeload 归档 SHA-256 为 `321b1ea92e72094faf5b40a2df699d7a1c4917f941ddd522d3ec13adf9e1df91`。不从个人安装目录取文件。

1. `lib/app_inputs.py` 校验源码、上游锁中的 npm 官方来源和 SHA-512，按清单核对构建步骤。使用 Node 22.23.1 和独立的 `plugins/.staging/<UUID>/checkout` 执行 `npm ci --omit=dev --ignore-scripts`，不执行依赖生命周期脚本。
2. 另一个无网络、无代理环境传递、无下载缓存挂载的普通用户容器执行 `node scripts/build-client.mjs --install`。上游脚本在专用暂存目录生成 `index.client.ts`、`server/tasks-chunk.ts`、高亮 worker 及依赖替身，保留 MIT `LICENSE`、`THIRD-PARTY-NOTICES.txt` 和服务端源码，裁去开发文件和 `node_modules`。不执行插件入口。
3. 编译容器只挂载可写的插件暂存目录和只读的项目源码。容器退出后，另一个断网容器验收并打包运行时，再生成应用清单。此时、离线装配和最终归档验收时都按相对路径分量排序，对每个普通文件的 `SHA-256  相对路径` 加换行再计算总 SHA-256，与 `provision.py` 中的 `BETTER_PASEO_TREE` 比较。换版须复核构建代码、权限、依赖、许可与运行时摘要。Paseo 从 `~/.local/share/paseo-plugins/better-paseo` 加载本地目录，不会替此目录执行安装构建。

**权限与隐私。** 这是受信任、无沙箱的插件。可读会话、工作区文件和本地编程工具的会话元数据，用本地凭据连接守护进程、管理 Agent，必要时启动 Codex app-server。默认检查更新、获取站点图标，桌面或网页端悬停链接时可请求页面标题。点击翻译会向外部服务发送所选文本；自填翻译密钥会以明文保存在守护进程的插件数据目录。自动生成新任务标题默认关闭，启用或手动生成时会向辅助 Agent 提交会话片段。镜像不预置账号、密钥、插件数据或个人偏好。

## 2. Paseo 与 DSH npm 安装闭包

[Paseo 0.22.4](https://github.com/getpaseo/paseo/releases/tag/v0.22.4)（Apache-2.0）和 DSH 0.2.2-rc.5（MIT）均有对应的公共 registry 发布元数据及 tarball。Paseo CLI 和 server 要求 Node `>=22.16.0`，DSH 要求 Node `>=24.9.0`。不要用 `npm pack` 的单包归档、`node_modules` 之外的 pnpm store 链接或仅保存 `package-lock.json` 代替完整安装闭包。

构建器只使用 [`lib/app-locks/`](../../lib/app-locks/) 中随源码保存的两组 `package.json` 和 `package-lock.json`，逐项检查公共 registry 地址和 SHA-512 完整性，用对应的 Node SDK 运行 `npm ci --omit=dev`。缺锁、根版本不符、安装或验证失败时不动态生成新锁。两个应用使用独立目录、临时 HOME 和空 npm 配置，复用下载缓存；更新版本时须同步审阅两份清单、传递依赖、安装脚本和许可。

归档根应仅包含 `paseo/` 与 `dsh/`；两者各含 `package.json`、`package-lock.json`、`node_modules/`，包括 `.bin/`、其相对链接和本机构建或上游预编译的依赖。若 `node-pty` 没有适用预编译产物，须在相同的 Node 22/Debian amd64 环境成功构建；失败时不要打包。Linux amd64 预编译 `node-pty` 和 ABI 匹配与否以 `require("node-pty")` 为准。再随相应包保留各自许可证和第三方通知，不加入 registry token、npm cache 或运行时数据。

## 3. Zinit 与 Powerlevel10k Git bundle

装配时以离线 bundle checkout 固定提交，并把 `origin` 设置回官方仓库。Powerlevel10k v1.20.0 的 `gitstatus/build.info` 对应 gitstatusd v1.5.4，其 Linux x86_64 归档哈希来自同版本 `gitstatus/install.info`。

构建器从官方仓库按 `COMMITS` 取回完整提交历史，只导出 `refs/heads/image-pin`。复用缓存时也在空仓库中重新导入并校验提交，再生成、验证 bundle。

## 4. 本地 AstrLink Guard INT8

[Magpie 0.1.7897](https://github.com/yetone/magpie/releases/tag/v0.1.7897) 使用 `magpie-cli-linux-amd64`，不使用桌面版。按发行资产 SHA-256 核对程序，许可取自[同版提交](https://github.com/yetone/magpie/blob/a065bc80e89a375c905cd16ce381a4b368d0b320/LICENSE)。保留 AstrLink Guard v0.1.3 固定修订，不安装 OpenAI Privacy Filter GGUF。模型为 Apache-2.0，基础 MiniLM 为 MIT；保留原始许可证、模型卡和基础模型许可证。装配额外用固定修订的 `SHA256SUMS` 校验这六份文件。

模型安装到 `~/.local/share/magpie/models/astrlink-guard/7216b6a3b897/`，母版打开本地秘密和个人信息脱敏以及该模型，默认关闭请求内容记录、所支持代理的遥测、应用及用量统计、OpenTelemetry 导出和自动更新/下载；需要时手动更新。镜像不携带供应商凭据或个人 OpenCode 配置。

## 5. 四个 Magpie 社区插件

构建器校验第 1 节从 [Magpie Community 源仓库](https://github.com/magpie-community/plugins/tree/e23fc2f88d098f2b9fa60d158f7b01efee1bd2cc) 下载的固定提交归档；提交、SHA-256 和包版本见 [`magpie-plugins.lock.json`](magpie-plugins.lock.json)。只提取 Qoder 0.2.117、Trae 0.2.115（包含 Trae CN）、WorkBuddy 0.2.103 和商汤小浣熊 0.1.49 锁定的运行文件、包元数据、说明及许可。保留 MIT 许可原文、Qoder 的 `LICENSE-CLIProxyAPI` 和 Trae 的第三方通知及 Apache-2.0 许可。

四款都以本地目录注册到 Magpie，出厂关闭且关闭插件自动更新；首次配置第四步默认全选，可改选或取消。构建不执行插件、不安装 npm 依赖；Magpie Web 的用户服务用镜像预装的 Bun 运行插件，首次启动不必下载安装插件或 Bun。它们是社区供应商接入，并非供应商官方客户端；实际使用时由用户自行选择供应商并登录自己的账号，构建不触发登录或签到，也不复制旧镜像的 `plugin-auth.json`。验收按锁中的 `treeSha256` 核对全部运行文件及许可。

### Magpie Skills

技能归档由构建流程单独装配，按 [magpie-skills.lock.json](magpie-skills.lock.json) 校验，不追加到应用的 `SHA256SUMS`，也不读取个人 Library。

内部镜像包含全部 28 项技能及每项的上游通知或许可文件。`doc-coauthoring` 未声明明确许可（`NOASSERTION`），第三方 XML Schema、字体和内嵌组件的分发条件也尚未逐项核清。现有试装范围不代表获准对外再分发，详见[授权缺项](../../SOURCES.md)。不要把运行时的 `library.json`、个人备份或登录信息加入镜像。

## 6. 许可、对应源码与输入清单

`licenses.tar.gz` 保留 `LICENSE_ROLES` 对应许可和 gitstatusd（GPLv3）、libgit2 的源码，以及 Lightpanda 的上游源码归档。Lightpanda 归档不含全部 V8 等依赖，不能当作完整对应源码；其许可与分发义务见[来源与许可范围](../../SOURCES.md#预构建制品的试装范围)。构建器按 `NOTICES` 与 `SOURCES` 获取并校验原文，按 MIT、Apache 顺序合并 uv 许可，按 Node 22、24 顺序合并 SDK 许可。DSH 使用包内 `LICENSE`，校验其与上游源码 blob `c1f7a78e89e4e4dc7b86664c3b3c76eb5eee1785` 的内容一致。发布者须审阅附带的第三方通知和 GPL 源码分发义务，不能只以哈希或许可证标签代替审查。Magpie 的额外第三方通知可由经校验的同版制品运行 `magpie licenses` 导出；npm 依赖及原始发行包内已有的许可也应保留。

## 7. 构建与副本的边界

- Paseo、Magpie 两个 systemd 用户单元通过镜像中的 `default.target.wants/` 相对链接启用。构建时在 RootFS 中写入 `/var/lib/systemd/linger/agent` 空文件，预先为 `agent` 启用 linger，不连接宿主的用户管理器。Paseo 和 Magpie 连接时继承运行时代理变量，不把当前配置写进镜像。
- 这两个服务和按需共享 OpenCode 使用同一 `agentapps.slice`，不改 provider 启动命令或接管外部端点。用户管理器加载时按 Linux 可见内存自动设置组软阈值与交换上限；`just -g memory` 查看[分档、覆盖与诊断](../../docs/INSTANCE.md#应用组内存与交换额度)。
- [OpenCode 共享服务](../../docs/INSTANCE.md#paseo-与终端共享-opencode)不挂入 `default.target.wants/`。Paseo 0.22.4 的 `opencode/runtime-client.js` 缓存选择，`v2/service-selection.js` 通过 `@opencode/client/service` 发现兼容服务（2.x 且不低于 2.0.10），`v2/shared-service.js` 核对配置目录并负责工具桥。镜像在启动 Paseo 前用同一客户端发现服务；不调用可替换进程的 `Service.ensure`，不注入提供商环境、不预制运行时插件。升级时复核这些行为、Node 路径和服务端兼容性。
- 母版只有无密码的 Paseo `config.json` 和 Magpie 隐私设置。仅当本副本的 `agent` Linux 密码已设置且日期不是首次改密标记时，才会生成或读取 `0600` 的 `~/.paseo/initial-password`；Paseo 密码以 bcrypt（成本 12）记入配置。Paseo 自身在首次启动时生成本副本的 `server-id` 与 daemon keypair，监听 `127.0.0.1:6768`，不启用 relay。
- 仅在合规前台终端首次完成向导时调用凭据助手的 `--first`，尊重已有隐藏设置。后续登录只提示查看命令。`just -g passwd paseo show` 可在私密终端手动查看，不能通过管道或重定向读出。隐藏不删除初始密码、不停止服务；修改 Paseo 密码以后不再回显已失效的初始密码。
- Magpie Web 和 Paseo 的服务 `PATH` 只列 Linux 目录，包含 `/usr/local/bin`。不保存构建机或安装时的 `PATH`，也不单独添加 Windows PowerShell 所在目录。Windows 命令由[实例互操作入口](../../ARCHITECTURE.md#实例侧账号配置和服务)提供。
- `just -g service magpie open` 经 Windows PowerShell 的 stdin 传入带 key 的链接，不在命令行参数和终端打印 key；需要 WSL interop。服务启动或 `just -g passwd magpie show` 首次查看时在 `~/.config/magpie-windows-web/web-key`（`0600`）初始化本副本的 key，打开网页只读取该文件。Web 和 gateway 分别只听 `127.0.0.1:3431` 与 `127.0.0.1:3426`；Web 服务日志中的 key 会被过滤。打开浏览器不代表服务已就绪。
- `just -g passwd paseo change` 只保存新密码的 bcrypt 哈希并删除旧初始密码文件；`just -g passwd magpie change` 替换服务需要的 Web Key，并关闭自动回显。两者均在释放凭据锁后重启对应用户服务。`just -g passwd magpie hide` 只关闭自动回显，显式查看仍可用。
