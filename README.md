# WSL Agent Image

把常用的命令行工具、开发环境和 AI 编程助手打包成可重复导入的 WSL 2 镜像。选 Debian 13 或 Ubuntu 24.04，在 Linux 上构建一次，就能在 Windows 上创建多个独立实例。每个实例首次启动时再设置密码、代理和工具账号。

**选一条适合你的路线：**

1. **没有本地 Linux**：在自己的独占 Colab CPU 运行时，用普通账号[装配 Debian 13 Core 或 Agent](docs/maintainers/PUBLIC-CORE.md)，不需要 Docker 或 GitHub 个人访问令牌（PAT）。
2. **有 Linux 或 WSL2，不想装 Docker**：用[公开瘦种子](docs/maintainers/PUBLIC-CORE.md)装配 Debian 13 的 Core、Agent 或 Full。只有生成 Full 运行层需要 Landlock ABI ≥ 6（上游 Linux 6.12 起）。
3. **有 Linux 和 Docker**：从 Debian 或 Ubuntu 的官方 amd64 归档[完整构建镜像](#从源码构建)，不依赖公开瘦种子。

公开提供项目源码、Debian 13 瘦种子和[对应源码 Release](https://github.com/shiratori3/wsl-agent-image/releases/tag/debian13-sources-4ec0643d6432)。瘦种子是系统底座，不能直接导入 WSL。**Full 和预构建整包不对外分发。** 已有交付包？直接看 [Windows 导入与首次配置](#拿到交付包)。

[本地检查与预览](#本地检查与预览) · [拿到交付包](#拿到交付包) · [从源码构建](#从源码构建) · [安全与隐私](#安全与隐私) · [文档导航](#文档导航)

## 发行版与当前状态

| 项目 | Debian 13 | Ubuntu 24.04 |
| --- | --- | --- |
| 构建参数 | `debian-13`（默认） | `ubuntu-24.04` |
| 产品标识 | `Debian13-Agent` | `Ubuntu2404-Agent` |
| 默认实例名 | `debian13-agent` | `ubuntu2404-agent` |
| 导入文件 | `files/debian13-agent.tar.gz` | `files/ubuntu2404-agent.tar.gz` |
| 构建方式 | 按版本锁复现；另有滚动 APT 维护流程 | 仅按独立版本锁复现 |
| 浏览器 | Lightpanda 无头自动化；Windows 浏览器和 F12 图形调试 | Lightpanda 无头自动化；Windows 浏览器和 F12 图形调试 |
| 已验证 | 目标预检、合成归档封包与校验；锁定 Docker Core 构建、公开瘦种子发布与匿名回读；Colab 免 PAT 装配 Core、Agent 并预取 Full；本机 WSL2 无 Docker 装配 Full 和临时副本实测；断网客体 Lightpanda 回环页与 CDP 验收 | 目标预检、合成归档封包与校验；另有[基础包构建和离线验收记录](BUILD.md#ubuntu-历史验证记录) |
| 预构建整包 | 不对外分发 | 不对外分发 |

**公开免 PAT 拉取和 Colab 复现仅提供 Debian 13。** Colab 已完成 Core 和 Agent 装配与静态验收，Core 跨端比较仍有 7 处路径差异。Full 已从空缓存预取 946 件原件，但实测容器无法使用 Landlock，须在支持 Landlock ABI ≥ 6 的 Linux 或 WSL2 上[生成运行层](docs/maintainers/PUBLIC-CORE.md#实测记录与已知限制)。

**Ubuntu 24.04 仅供本地使用。** 因 [Canonical 对修改版的商标与再分发限制](SOURCES.md#ubuntu-本地使用与源码审计)，项目不发布 Ubuntu 瘦种子。已用自建的锁定 Core [投影本地种子并离线装配三档](BUILD.md#ubuntu-本地瘦种子)，未做 Ubuntu Colab 或 WSL 实机验收。

两个产品各有系统锁、缓存、升级基线和 Zed 便携包绑定，不能混用。
Ubuntu 的 `just` 1.60.0 和 `dust` 1.2.8 使用独立的[静态工具锁](COMPONENTS.md#ubuntu-独立工具)，不由 APT 更新。

两产品三档均按锁装配 Lightpanda。[断网 Core 客体](docs/maintainers/TESTING.md#断网-core-浏览器功能验收)已验证版本、回环页与 Playwright CDP，真实 WSL 环境尚未实测。母版不预装 GUI，图形调试请用 Windows Chrome 和 F12。旧实例不会自动移除已有浏览器。

两种发行版均未完成当前 17 件完整包从零构建到部署的端到端验证。
Debian Full 临时副本已验证 OpenCode 2.6.7、端口避让和五款预装插件的按需启用。Windows PowerShell 5.1 向导、真实供应商账号登录及 Ubuntu 完整镜像实装仍未验证。每个最终交付包仍须分别做[实机验收](docs/maintainers/TESTING.md#验收最终交付包)，包括服务自启、Zed 连接、浏览器和输入法。
[现有制品的试装限制](SOURCES.md#预构建制品的试装范围)不改变 [Apache-2.0 授予的源码权利](#许可边界)。

## 包含什么

构建支持 `core`、`agent`、`full` 三种应用档位，省略 `--profile` 时保持 `full`。以下表格描述 **Full**；Core 和 Agent 的范围、系统 Docker 默认行为及基线信任边界见[系统基线与应用配置](ARCHITECTURE.md#系统基线与应用配置的边界)。10 件基础包与 17 件完整包仅区分 Windows 附件，不选择档位。

| 层次 | 内置或默认启用 | 需要另行操作 |
| --- | --- | --- |
| 系统 | systemd、Docker CE、Zsh、tmux、just、chezmoi | 首次设置 `root` 与日常账号 `agent` 的密码 |
| 工具链 | mise、Node 22.23.1、pnpm、Bun、uv、RTK 1.3.0 | DSH 自带 Node 24.22.2，不替换终端默认版本 |
| 无头浏览器 | Lightpanda 1.0.11（AGPL-3.0），用于无头 CDP/Playwright 自动化，不进入公开瘦种子 | 按需启动；有兼容性限制，真实 WSL 尚未实测 |
| 编程与会话 | OpenCode 2.6.7、DSH 0.2.2-rc.5、Paseo 0.22.4、Better Paseo 1.12.0 | Better Paseo 出厂关闭；按需登录并配置 MCP 授权 |
| Magpie | CLI 0.1.7897、AstrLink Guard 本地脱敏、[28 项技能](assets/apps/README.md#magpie-skills) | 使用前检查各技能的运行依赖 |
| Magpie 社区插件 | Qoder、Trae（含 Trae CN）、WorkBuddy、商汤小浣熊 | 出厂关闭，首次配置第四步默认全选；按需登录 |
| 离线选装 | RootFS 内含 Codex、AGY、Clash、Mihomo、Zashboard 等制品 | 在配置向导中选择；预置制品不等于已安装或已登录 |
| 联网选装 | 随附五份输入法偏好模板 | 按需下载 Fcitx5、Rime 和输入方案 |

详见[应用版本与插件](assets/apps/README.md)、[组件来源与许可](COMPONENTS.md)和[实例命令](docs/INSTANCE.md#实例常用命令)。

## 从构建到首次启动

```mermaid
flowchart LR
    A["源码、版本锁、官方归档"] --> B["Linux amd64：准备输入"]
    B --> C["断网装配与封包"]
    C --> D["未初始化的 RootFS"]
    C --> E["Windows 向导、清单和说明"]
    F["完整包的 7 件附件"] --> E
    E --> G["Dashboard 手动导入"]
    D --> G
    G --> H["首次交互终端：改密与配置"]
```

构建不操作已有 WSL。导入后的磁盘与交付归档相互独立，替换向导不会更新已有实例。
选项 `5` 只升级指定范围的命令和配置，不升级操作系统或应用本体。

## 拿到交付包

源码目录的 `files/` 只有清单，不含 RootFS、MSI 或 Zed 便携包。请使用交付包中的 BAT，不要直接运行源码目录里的 BAT，也不要从已经登录的实例制作母版。

以下步骤适用于带 Dashboard 的完整包。只有源码或基础包时，先看[构建与附件要求](#从源码构建)。

1. 在 x64 Windows 上完整解压外层交付包，保留 `files/` 结构，**不要解压里面的 `.tar.gz`**。
2. 读交付根目录的 `请先阅读.md`。用独立可信渠道提供的 SHA-256 核对文件；同包清单不能证明来源。
3. 关闭屏幕共享，双击 `Prepare-WSL.bat`。它用系统 Windows PowerShell 5.1 启动向导，无需预先提升整个窗口。
4. 选 `1` 查看状态，或直接选 `2` 准备 WSL。在 Dashboard 中选择对应的 RootFS、上表实例名和独立空目录。
5. 导入后回向导选 `3 → 1`，完成 Windows 命令绑定、改密和首次配置。不要从 Dashboard 首次启动。
6. Full 在实例内运行 `just -g services` 核对服务，再按需运行 `opencode`；精简档按随包说明检查命令，不存在 Full 的共享服务。

以后选 `3 → 2` 打开 Windows Terminal，`3 → 3` 启动 Zed。`4` 只准备所选便携工具。
如已存在同名实例，不要覆盖或重复导入。换名测试副本不能用固定指向默认实例的 `3` 或 `Start-Zed.cmd`。

遇到问题先看随包的 `files/常见问题与排障.md`。源码中的[通用说明](docs/common/)是带占位符的模板，
其中相对链接按交付目录解析。部署权限、UAC 和退出码见 [Windows 向导](docs/maintainers/WINDOWS-WIZARD.md)。

## 本地检查与预览

在 Linux 源码根目录使用 Bash 和 Python 3.11+。这两条命令只核对目标登记、系统锁与完整附件清单绑定，
不下载、不启动 Docker，也不检查七件附件是否已经缓存。

```bash
bash build.sh --distro debian-13 --check-target --full
bash build.sh --distro ubuntu-24.04 --check-target --full
```

想先了解首次配置，在 Linux 或 WSL 终端任选一条。模拟器不安装程序，不要输入真实凭据。

```bash
python3 -IB scripts/preview.py             # 交互演练，从网络代理开始
python3 -IB scripts/preview.py --menu      # 直接进入配置中心
python3 -IB scripts/preview.py --summary   # 只打印模拟完成页
```

预览 Windows 菜单可在装有 PowerShell 7 的环境中运行：

```powershell
pwsh -NoLogo -NoProfile -File ./scripts/preview.ps1
```

Windows PowerShell 5.1 使用 `powershell.exe` 而不是 `pwsh`。
完整菜单模拟与交付脚本的 `-Preview` 不同，后者只预览首次配置。见[交互预览与回放](docs/maintainers/PREVIEW.md)。

## 从源码构建

需要可信的 Linux amd64 主机、本地 Docker、可写磁盘和网络。装配容器需要额外挂载和设备权限。
联网阶段的 npm 安装脚本能读取传入的代理变量。先按[构建机要求](BUILD.md#准备构建机)检查是否含个人口令或内网信息，再核对[来源](SOURCES.md)。

以下示例构建 Debian **基础包**。从源码根目录在同一 Bash 会话中运行，**不要预建输出子目录**。

```bash
mkdir -p -- .tmp
WORK=$(mktemp -d -- "$PWD/.tmp/agent-image.XXXXXXXX")
OUT="${WORK:?工作目录创建失败}/debian13-agent"
bash build.sh --distro debian-13 --reproduce "$OUT"
```

Ubuntu 请同时更换目标和输出名称，见 [Ubuntu 基础包](BUILD.md#ubuntu-基础包)。

选择精简档或复用锁定系统基线时，按[基线和 Profile 接口](BUILD.md#锁定系统基线)指定发行版、档位及独立可信摘要；无参示例仍构建 Full。按档位选择应用输入，不以未选组件齐备作为构建前提。

- **基础包（10 件）**：RootFS、向导、升级附件、清单和四份说明；不需要实际的 Zed ZIP，也不附带 Windows 安装附件。
- **完整包（17 件）**：六件官方附件可自动获取。**本项目不提供预制 Zed 便携 ZIP。**
  请先确认有权重封装，按目标[自行制作第七件附件](BUILD.md#自行制作同版-zed-便携包)，独立核验成员和整包 SHA-256。
  确认与绑定一致后放入[目标专用缓存](BUILD.md#发行版参数与候选限制)，再用 `--reproduce-full` 指定新的输出目录。
  `--windows-offline` 只限制 Windows 附件准备阶段，不代表全程断网。
- **摘要不一致时先停止**，不要跨产品改名复用。独立复审后，Debian 仅在同版、成员、其余附件及默认项不变时可用
  `--portable-sha256` 重绑整包摘要；Ubuntu 须单独复核增量锁及其文件摘要。见[审核与绑定](BUILD.md#审核与绑定)。
- **手工 `--inputs`**：仅适用于已有完整制品的 Debian 维护者。需备齐 18 件应用制品、
  `SHA256SUMS`、组件和技能等输入，不能只准备技能包。见[高级构建流程](BUILD.md#构建和封包)。

## 网络默认值

| 用途 | 出厂配置 |
| --- | --- |
| DNS | `127.0.0.13` 上的 dnsmasq，转发到 `223.5.5.5`、`223.6.6.6`，不自动生成 `resolv.conf` |
| APT | Debian 使用 USTC；Ubuntu 使用 Ubuntu 官方归档与安全源 |
| 用户工具 | npm、pnpm、Bun 使用 npmmirror；[mise 下载 Node](assets/base/zsh/20.mise.sh) 使用 `https://npmmirror.com/mirrors/node`；pip、uv 使用清华 TUNA |
| Docker CE 软件源 | 锁定构建使用官方源；Debian 滚动构建默认阿里云，可指定 `official`。这不是 Docker Hub 代理 |
| 本机界面（Full） | Paseo `localhost:6768`、Magpie Web `localhost:3431`；本地 MCP 网关端口 `3426` |

实例默认没有代理订阅。构建阶段的 npm 锁使用官方 registry，不跟随实例里的镜像配置。
访问内网域名或安装私有依赖前，先核对[网络默认值与修改位置](docs/INSTANCE.md#网络默认值与修改位置)。
Windows 用户的 `.wslconfig` 可能影响其所有 WSL 2 发行版。

## 安全与隐私

- 母版不携带个人登录态。新版首次配置完成时可能明文展示一次初始凭据；不要录屏、重定向或转发带密钥的链接。
  旧实例的提示行为可能不同。多个实例并行时，先确认端口归属再登录。
- Magpie 默认启用 AstrLink Guard 在本地对密钥和个人信息脱敏。脱敏可能漏检，也不覆盖其他工具的所有外发请求。
- **Better Paseo 出厂关闭，没有独立沙箱。** 启用后能读取会话与工作区、操作 Agent，并默认联网检查更新及获取图标，
  悬停链接可能请求页面标题。翻译会向外部服务发送所选文字，自填的翻译密钥以明文保存在本机。
  使用敏感项目之前请阅读[插件权限](assets/apps/README.md#better-paseo)。
- 升级前先备份。部分系统组件会直接覆盖本地修改；请核对[覆盖清单、合并和恢复规则](docs/maintainers/UPGRADE.md)。
  不要把初始化后的实例、使用过的便携目录或下载缓存当作干净制品交付。

## 文档导航

| 任务 | 入口 |
| --- | --- |
| 使用实例、配置网络、管理服务 | [实例手册](docs/INSTANCE.md) |
| 理解构建、导入和运行时边界 | [整体架构](ARCHITECTURE.md) |
| 用 Debian 13 瘦种子装配镜像 | [免 Docker / Colab 公开瘦种子复现](docs/maintainers/PUBLIC-CORE.md) |
| 构建、复用归档、准备附件 | [构建指南](BUILD.md) · [组件清单](COMPONENTS.md) |
| 演练菜单、维护 Windows 向导 | [预览](docs/maintainers/PREVIEW.md) · [向导与换包](docs/maintainers/WINDOWS-WIZARD.md) |
| 更新旧实例、验证交付 | [离线升级](docs/maintainers/UPGRADE.md) · [测试与验收](docs/maintainers/TESTING.md) |
| 修改源码或文档 | [贡献指南](CONTRIBUTING.md) |

## 许可与声明

这是个人免费维护的非官方项目，与 Debian、Docker、Git 等上游项目无隶属关系，也未获得其背书。“官方”仅指对应上游来源或本项目维护的模板，不表示上游认可本项目。维护者按变更增量审核并记录证据与未核实项；单人审核不等同于独立第三方审计或完整安全保证。

### 许可边界

**本项目有权授权的自有源码，以及[一份 WSLg 恢复脚本和五份 Fcitx5 偏好模板](SOURCES.md#六份附带文件的许可)，均采用 [Apache License 2.0（Apache-2.0）](LICENSE)。**
第三方文件、依赖、模型和数据仍适用各自的许可与条款；权属或授权未核实的内容不因收录而获得 Apache-2.0 授权。

根许可证不授予整套 RootFS、Windows 附件或便携包的再分发权。AGY 的适用协议、`doc-coauthoring` 及技能内嵌资产的授权、
GPL 组件的对应源码提供方式和 Zed 重封装权限仍须分别核对。详见[来源与许可范围](SOURCES.md)。
