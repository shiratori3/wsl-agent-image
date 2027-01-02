# 实例配置与运行手册

本文介绍导入后的初始化、实例服务、网络和资源配置；命令操作真实实例，执行前请保存工作并核对作用范围。默认路径以 Debian 为例，Ubuntu 使用对应的 `ubuntu2404-agent` 产品路径，具体差异见[发行版说明](distributions/ubuntu-24.04.md)。已有实例不会自动获得新母版的配置。

[首页](../README.md) · [首次登录](#首次登录与用户配置) · [常用命令](#实例常用命令) · [网络与软件源](#网络默认值与修改位置) · [共享服务](#应用与共享服务) · [选装组件](#可选组件与实例配置) · [内存额度](#应用组内存与交换额度) · [恢复 WSLg](#手动恢复-wslg-图形窗口)

## 档位与实例命令

除本节及明确说明外，本文配置中心、服务、凭据、历史、恢复和内存命令均针对 **Full**，不适用于 `core` 或 `agent` 精简档。档位由构建时选择，10 件或 15 件只表示 Windows 附件规格。各档都保留首次设置 `root`、`agent` 密码、Windows 命令绑定、Shell 和通用语言工具；系统 Docker 不自启，`agent` 不加入 docker 组。

精简档使用独立的 `just -g` 入口；以普通 `agent` 运行 `just -g list` 查看本版命令，`just -g init` 继续首次设置，`just -g setup` 配置可选项。`agent` 档另带独立 OpenCode、RTK 和离线 Codex 选装；`core` 不带这些组件。精简档不带 Paseo、Magpie、Mihomo、共享服务、官方模板历史或统一服务凭据；具体流程以随包精简说明为准。更多选材及构建边界见[架构](../ARCHITECTURE.md#系统基线与应用配置的边界)，选项 `5` 的差异见[精简档升级](maintainers/UPGRADE.md#精简档升级)。

### 三档通用检查

完成首次设置后，以普通 `agent` 运行。先看 `just -g status`，排障时再看 `just -g doctor`。需要交给程序读取时用 `just -g doctor --json`，不必解析彩色终端文本。

| 命令 | 用途 |
| --- | --- |
| `just -g version` | 核对发行版、镜像标记和本批工具、插件的参考版本；离线升级命令不会替换应用 |
| `just -g network` | 查看 DNS、代理和软件源配置及调整入口；配置存在不代表能连通外网 |
| `just -g plugins` | 查看预装插件的开关及配置入口，不代表插件已登录 |
| `just -g services` | Full 检查用户服务；精简档说明适用范围 |
| `just -g upgrade-check` | 检查本地命令和模板，提示如何用同产品同档位附件升级；不在线判断是否最新版 |

`doctor --json` 输出一个对象，`schema_version` 为 `1`。先读 `distro`、`profile`，再根据 `health`（`ok` 或 `warning`）和 `suggestions` 处理；有告警时命令仍可正常退出。`applications` 和 `plugins` 只列该档预装项，精简档缺少 Full 服务属于正常情况。监听端口不能证明进程身份或登录成功。诊断不显示密码、令牌或代理地址。

旧精简实例用 Windows 向导 `5` 更新系统命令后，个人 justfile 仍保持原样。若找不到新命令，可运行 `/usr/bin/just --no-dotenv --justfile /usr/local/share/debian13-agent/instance.just doctor --json`；Ubuntu 将路径中的 `debian13-agent` 换成 `ubuntu2404-agent`。

## Better Paseo

两产品 Full 母版预装 `roundreddot/better-paseo` 1.12.0 和 Magpie 的 Qoder、Trae（含 Trae CN）、WorkBuddy、商汤小浣熊，出厂全关。首次向导第四步默认全选四款 Magpie 插件，可逐项切换、全关或取消；Better Paseo 单独询问，出厂时 `[y/N]` 回车保持关闭。启用不需下载，也不自动登录。Better Paseo 是非沙箱代码，可访问会话和工作区，启用后默认联网查更新、获取站点图标，翻译可能向外部发送文本。详见[来源、构建、权限与许可](../assets/apps/README.md#better-paseo)。不会改动构建机的应用，也不会携带供应商登录态。

之后可用 `just -g setup` 选 `7` 管理；回车保留 Better Paseo 当前状态。保存后可选择只重启配置变化且正在运行的服务，或仅保存、稍后手动重启；重启可能中断连接，请先保存工作。旧实例若缺少预装入口不会自动补装，配置也不会写入；升级附件不替换应用或插件。

## 副本初始化与网络

### 首次登录与用户配置

首次交互登录通过 `/usr/bin/just --no-dotenv --justfile /usr/local/share/debian13-agent/instance.just init` 运行系统持有的固定配方。它和 `agent` 使用的 `just -g init` 由同一模板生成，调用同一个终端入口。自动调用不查找项目或用户配方，root 分支还清空继承的 just 和 Shell 选项。手动入口会报告非前台或选装失败；自动入口不因选装失败阻止已改密账号进入终端。不要用 `sudo just -g`。

母版不带密码，`root` 和 `agent` 均锁定，`agent` 保留首次改密状态且不属于 `sudo` 或 `docker`。首次进入交互式 Zsh 或 Bash 时由系统启动文件引导初始化，无需登录 Shell，也不依赖 Dashboard 触发发行版 OOBE。`agent` 通过 Windows 互操作调用当前副本的 root 初始化入口，root 直接运行。非交互命令、管道与绕过启动文件的 Shell 不在此范围。这是首次使用引导，不是访问控制。

互操作不可用时，按对应交付包内 `files/常见问题与排障.md` 的“首次进入与凭据”从 PowerShell 恢复。不要直接运行[源码模板](common/常见问题与排障.md#首次进入与凭据)中的命令。若导入时改名，只调整 `--distribution` 后的目标实例名，不改 `--exec` 后的产品程序路径。

设置两个账号的密码后，才把 `agent` 加入 `sudo` 组。使用 Debian 自带的密码认证，不设置 `NOPASSWD`。不要在 AI 会话中输入管理密码；WSL 的 Windows 互操作不是隔离不可信代码的安全边界。

首次完成页列出开发、服务与备份入口。只有向导在锁内首次写入 `configured` 后，发起初始化的 `agent` 前台终端或合规的恢复登录终端才会自动展示一次未隐藏的初始凭据。选装部分失败不重置首次状态；完成前中断可继续，已完成的实例不会补发。没有控制终端的 PTY 自动跳过，显式 `just -g init` 则提示前台要求。

日常登录 Zsh 只提示 `just -g passwd paseo show`（仅未改过的初始密码）、`just -g passwd magpie show` 和服务简报；面板就绪时也提示 `just -g passwd zashboard show`。在私密终端执行，不要录屏或重定向。旧实例须成功升级受管登录模板才有此行为；保留的个人脚本请自行核对。

首次初始化容易出现三种只在真实副本中暴露的问题：

- **有 TTY 不代表有人操作。** WSL 为 systemd 启动的后台 `login -- root` 也可能有伪终端。[终端入口](../assets/base/debian13-agent-terminal)先检查 `WSL_DISTRO_NAME`、账号和三个标准流；[初始化入口](../assets/base/debian13-agent-init)核对本实例根设备、发起终端和镜像标记，再加锁。验证时先运行一次编辑器后台命令，再打开交互终端。
- **密码提示可能没有换行。** 让 `passwd` 直接从绑定的终端读取密码，及时转发提示。仅在明确报告两次输入不一致时重试当前账号；不能把 PAM 退出码 `10` 一律当作输错。测试时故意输错一次确认密码，检查不回退到前一个账号。
- **重启会掩盖首次启动故障。** `agent` 已启用 linger，首次改密前用户管理器可能因 `224/PAM` 启动失败。改密完成后请求启动 `user@1000.service`，不重启已运行的服务。先在同一次启动中检查 Paseo 和 Magpie，再验证重启后的自启。旧终端尚未取得 `sudo` 组权限时，新开登录会话复核。

### 手动恢复 WSLg 图形窗口

镜像内置 `/usr/local/bin/wslg-restart`，构建和验收使用同一份[恢复脚本](../assets/base/wslg-restart)。此工具不在启动、登录或初始化时自动执行。

窗口透明或不绘制时，在能使用 `wsl.exe --system` 的 WSL 终端运行 `just -g recover wslg check`。默认只检查进程身份，不发送信号。**恢复会断开所有发行版的 WSLg 图形窗口。** 检查通过并保存工作后，运行 `just -g recover wslg restart` 重建 Weston 和 MSRDC，再手动打开应用。无需关闭整个发行版。仅恢复图形子栈，不重启用户发行版或自动恢复应用；进程身份不明时会停止。

### Windows 资源与网络

**新配置最低 4 个逻辑处理器、4 GiB 内存**，各自不超过主机容量。这不是 WSL 本身的运行要求。只读查看会提示资源不足，不查配置文件。交互部署先检查平台，待重启仍优先返回 `3010`。只有首次安装才在选择来源前核对 `.wslconfig`：已有目录项保持不变；确需新建时，主机资源不足或重试后仍无法确认才停止。已有 WSL 不补写配置。

处理器建议取逻辑处理器数的一半向下取整，至少 4。交互查看、首次部署和 `-Preview` 优先按内存条容量之和判断，取不到时使用系统报告的物理内存。按原始字节判档，建议取一半向下取整，至少 4 GiB；主机不超过 16 GiB 时建议最高为 6 GiB。因此 16 GiB 或扣除少量硬件保留的 15.x GiB 均建议 6 GiB，超过 16 GiB 时取一半向下取整。**主机 8 GiB 及以下不建议启用 WSL**。建议值是按需使用的上限，不是启动时立即划走的容量。

VM 的 `swap` 取决于**最终选择的 WSL 内存**，不是主机总内存。把 WSL 上限（GiB）除以 8 向上取整，推荐值最少 1 GiB、最多 4 GiB。6、8、12、16、24、32、48 GiB 分别推荐 1、1、2、2、3、4、4 GiB。回车使用推荐值，自定义填正整数（例如 `6` 写入 `swap=6GB`）或用 `0` 禁用（写入 `swap=0GB`）。超过推荐值两倍只提示磁盘占用和频繁交换的性能风险，不另行确认，不改变原有整数范围。禁用会让内存峰值更容易触发 OOM。此项涉及当前 Windows 用户的所有 WSL 2 发行版；[应用组额度](#应用组内存与交换额度)不能给 VM 新增交换空间。

`-Configure` 只配置已就绪的 WSL，不触发安装。`-Install` 同时包含配置步骤。两种模式均不询问，只在当前 Windows 用户没有 `%USERPROFILE%\.wslconfig` 时创建，不读取共享目录中的参考文件，也不合并或替换已有配置。自动化默认处理器和内存仍取主机的一半向下取整，最低提高到 4 个逻辑处理器和 4 GiB。可分别指定 `-Processors`、`-MemoryGB`、`-SwapGB`，省略 Swap 时按上述公式计算；例如管理员执行 `.\Prepare-WSL.ps1 -Configure -Processors 4 -MemoryGB 6 -SwapGB 0` 明确禁用 VM Swap。`-Check` 和单独的 `-Preview` 不接受资源参数。

以下是新文件的网络配置片段。它影响该用户的**所有 WSL 2 发行版**，不是导入条件。公司网络要求使用 Windows 代理时请按需调整 `autoProxy=false`。配置变更需等 WSL 虚拟机完全停止后才生效；脚本不会执行 `wsl --shutdown`。

```ini
[wsl2]
networkingMode=nat
localhostForwarding=true
autoProxy=false
```

镜像关闭自动生成 `resolv.conf`，使用独立 dnsmasq；只改 Windows 的 `dnsTunneling` 不会切换实例 DNS。需要内网解析时先确认 WSL 能访问的 DNS 和分流策略。镜像不全局禁用 IPv6，不内置公共 Docker Hub 或 GitHub 代理。安装私有依赖前先设置私有源；构建输入仍按原有上游来源和校验流程准备。

#### 网络默认值与修改位置

以下是新母版的默认配置，并非连通性保证。更改前应考虑内网 DNS、私有源和组织网络策略；已导入实例不会随源码修改自动更新。

- **实例 DNS**：本地 dnsmasq 监听 `127.0.0.13`，上游为 `223.5.5.5`、`223.6.6.6`，缓存 4096 条，不读取系统 resolv.conf 或 hosts。Debian 修改 `/etc/debian13-agent-dnsmasq.conf`，Ubuntu 修改 `/etc/ubuntu2404-agent-dnsmasq.conf`；构建模板是 [`assets/base/dnsmasq.conf`](../assets/base/dnsmasq.conf)。
- **实例 APT**：Debian 默认 USTC 的 `debian` 与 `debian-security`，套件为 trixie、trixie-updates、trixie-security；Ubuntu 默认 `archive.ubuntu.com/ubuntu` 与 `security.ubuntu.com/ubuntu`，套件为 noble、noble-updates、noble-security。实例中按需修改 `/etc/apt/sources.list.d/debian.sources` 或 `/etc/apt/sources.list.d/ubuntu.sources`；构建模板分别为 [`debian.sources`](../assets/base/debian.sources) 和 [`ubuntu.sources`](../assets/base/ubuntu.sources)。
- **用户软件源**：npm、pnpm 与 Bun 默认 `https://registry.npmmirror.com/`；pip、uv 默认 `https://pypi.tuna.tsinghua.edu.cn/simple`；mise 的 Node 下载源为 `https://npmmirror.com/mirrors/node`。分别在实例的 `~/.npmrc`、`~/.bunfig.toml`、`~/.config/pip/pip.conf`、`~/.config/uv/uv.toml` 和 `~/.config/zsh/20.mise.sh` 中按需调整；恢复受管配置可能覆盖这些改动。
- **Docker CE APT**：滚动构建默认 `https://mirrors.aliyun.com/docker-ce/linux/<发行版>`，可通过 `DEBIAN13_AGENT_DOCKER_SOURCE=official` 改用官方源；锁定构建使用官方源。构建时选择的仓库写入实例 `/etc/apt/sources.list.d/docker.sources`，实例内后续 APT 更新沿用该配置。它是 Docker 软件包源，**不是 Docker Hub 镜像或拉取代理**。构建输入、校验和系统缓存策略见[构建指南](../BUILD.md)。

## 应用与共享服务

### Magpie 通用指令与 Skills

新副本将[通用指令](../assets/apps/magpie-instructions.md)写入 Magpie Library，并分发给 OpenCode。模板覆盖注释、工作区、交付和共享 MCP 使用边界，不含个人路径或自建服务凭据。更新通用指令时修改项目模板，不读取构建者的配置。初始分发不代表每次启动都会覆盖用户修改。

[技能清单](../assets/apps/magpie-skills.lock.json)固定三个上游的 28 项选择：`anthropics/skills` 17 项、`backnotprop/pstack` 7 项、`mattpocock/skills` 4 项。内部镜像预置技能不等于安装了其所有运行依赖，使用前检查相应 `SKILL.md` 和脚本要求。

### Paseo 与终端共享 OpenCode

按当前源码新建的 Debian 和 Ubuntu 母版使用 Paseo 0.22.4 与 Magpie CLI 0.1.7897。向导选 `5` 不会替换应用本体、Paseo 插件或 `.paseo/config.json`；旧归档也不能靠重新打包获得新插件。版本、来源与校验方式见[应用制品说明](../assets/apps/README.md)。

Paseo 0.22.4 支持发现同用户的 OpenCode 2.6.7，无需另装 SDK。账号初始化完成前 `paseo.service` 不启动。改密完成、用户总线就绪后，以 `agent` 补发一次启动请求，避免用户管理器已运行却错过首次启动。冷启动仍由用户管理器拉起。Paseo 先通过原有改密检查和凭据初始化，再执行[共享服务预检](../assets/apps/debian13-agent-opencode)，最后启动守护进程。预检通过 Paseo 自带的 `@opencode/client` 2.0.10 调用 `Service.discover`，由客户端核对注册信息、`/api/info` 响应、PID 和版本；不把动态地址或认证信息写进模板。

- **已就绪**：直接复用。**冷启动**：没有注册或明确拒绝连接时，向用户管理器请求启动独立的 `debian13-agent-opencode.service`，由 `opencode serve --service` 负责注册、并发竞争和认证。单元不单独开机自启。已有端点响应但未就绪或探测超时时，只等待，不另起进程。通常等待 15 秒；首次使用空闲默认端口时等待 20 秒，若单元已退出且端口被抢占，再预检一次并最多等待 15 秒。不以进程创建或端口打开代替就绪。
- **多发行版并存**：共享模式默认监听 `127.0.0.1:49374`，上游不会自动换端口。预检在本实例加锁后复查注册和用户单元；仅在没有可用服务、没有已有服务配置且默认回环端口被占用时，尝试分配空闲端口（最多三次）。预检在空的临时配置和状态目录中运行 `opencode service set port`，校验后只在 `~/.config/opencode/service.json` 不存在时创建它，冷启动沿用。不会读取其他发行版的注册凭据。已有配置（包括仅有密码的配置）不改写；自定义目录需自行核对。端口从释放到服务绑定之间仍可能被抢占，遇到冲突先核对本实例配置和用户单元日志，不要停止其他实例的服务。
- **保留配置后仍冲突**：OpenCode 成功监听后可能只把密码写入配置。此时即使没有显式端口，预检也不会覆盖该文件。确认本实例没有活动共享服务或残留注册，并保存工作后，才可用 `opencode service set port <空闲端口号>` 指定端口，再运行 `just -g service opencode ready`。该设置命令会尝试停止注册进程；无法确认归属时不要执行，也不要把配置或注册文件内容贴入日志。
- **预检失败**：不阻止 Paseo 启动。未发现兼容服务时，Paseo 可以按原逻辑自管进程；若已选中共享服务后连接或工具桥失败，不保证自动切换。不要手动设置 `PASEO_OPENCODE_SERVER_URL` 或向提供商添加进程环境覆盖来强制共享，这些设置会改变原生选择。特殊启动包装也可能要求独立进程。
- **检查与恢复**：`just -g service opencode status` 只做发现，`just -g service opencode ready` 按需启动并验证。两者都不重启 Paseo、不停止共享服务。Paseo 会缓存选择；服务退出、地址变化或先前已经回退时，先确认共享就绪，保存工作并协调其他会话，再执行 `just -g service paseo restart` 重新发现。服务是否已被 Paseo 采用，需结合实际会话和 Paseo 日志中的 `Using existing OpenCode v2 server` 判断。不要把发现成功当作接入或工具桥已可用。
- **生命周期**：Paseo 停止只释放共享连接。由本实例用户单元启动的服务随用户管理器结束，外部已运行的服务仍归原启动者管理。切换代理不会强停共享服务；已运行的 OpenCode 不会因此自动取得新环境。需要刷新时先协调所有使用者。

### Magpie MCP 路由

新副本为 OpenCode 预置一个本地入口 `http://127.0.0.1:3426/mcp/magpie/hub/opencode`。Magpie 在 Library 中启用 MCP 路由（`mcpHub`），将以下三个远程服务交给 OpenCode，不另开监听端口：

- GitHub：`https://api.githubcopilot.com/mcp/`，使用前由各副本用户在 Magpie 中配置本人授权。
- Context7：`https://mcp.context7.com/mcp`，查询技术文档。
- Exa：`https://mcp.exa.ai/mcp`，搜索与抓取网页。

本地路由就绪不代表上游已授权或可联网。调用工具时，请求会发往对应服务。母版不包含令牌、认证头或共享网关密钥；不要将使用后的 `library.json` 回收到镜像模板。此预置不会改写已安装的 WSL 实例。

在新副本中运行 `just -g service magpie library` 核对三个服务是否指向 `opencode`，再在目标项目目录用 `just -g service mcp list` 检查 `magpie` 连接。后者会调用 OpenCode CLI，可能唤起服务，不是只读发现。若本地连接正常但某个工具不可用，先检查授权和出站网络；有授权后再分别做只读查询。

镜像未安装或注册 Serena、Chrome DevTools 等重型本地 MCP。日后另行安装时默认关闭；确有需要再从 OpenCode 的 `/mcps` 在目标目录按需连接。先核对同目录其他终端、Paseo 会话和在途任务；已有连接只借用。结束时复核目录及使用者，仅断开本次新建且确认无人使用的连接，无法确认则保留并交接。不要为此重启共享服务。


## 可选组件与实例配置

**新版交付目录没有 `files/optional/` 是正常的。** 10 件和 15 件两种包都把 Linux 选装源放在 RootFS 内：Debian 为 `/usr/local/share/debian13-agent/optional/`，Ubuntu 为 `/usr/local/share/ubuntu2404-agent/optional/`。导入后用 `just -g setup` 选装，不必访问 Windows 交付盘。安装源已内置不代表已启用，也不代表账号登录、模型或订阅可离线使用。

旧目录中的 `codex`、`agy_cli_linux_x64.tar.gz`、`mihomo`、`zashboard.zip` 和六份许可、声明及源码材料均已内置。另有 13 件 [Clash for Linux 离线附件](../COMPONENTS.md#clash-for-linux-离线附件)，共 23 件。校验依据是[组件锁](../components.lock.json)，不是 Windows 的 `packages.json` 或旧目录的 `SHA256SUMS.txt`。内置文件损坏时按同版可信归档恢复，不要把旧目录补进新交付包。升级这些安装源需要更新锁和 RootFS，不能靠选项 `5` 或换 Windows 附件完成。

`agent` 首次改密后依次选择网络代理、编程工具、中文输入法和预装插件。用户管理器先启动以供代理配置使用，四步完成后再检查并集中显示 Paseo、Magpie 的状态和入口。随时运行 `just -g services` 复查。

在网络代理菜单按回车或选 `0` 保留当前代理（出厂无代理），选 `1` 明确设为无代理，选 `2` 设置 Windows NAT 端口（默认 `7890`），选 `3` 离线选装订阅组件，启用订阅需另行确认。选 `2` 前先确认 Windows 代理允许来自 WSL 的局域网连接。端口无效时原处重输，`Q` 取消本次设置。已是无代理且没有 Mihomo 配置时，选择无代理无需再次确认，也不会重启服务。编程工具和中文输入法均可选 `0` 或回车跳过。

代理菜单选 `3` 后，安装脚本从镜像离线展开 [wnlen/clash-for-linux](https://github.com/wnlen/clash-for-linux)、yq、subconverter 和四份 GEO 数据，安装或复用 Mihomo 和 Zashboard。版本及许可见[组件说明](../COMPONENTS.md#clash-for-linux-离线附件)。不执行上游安装器、不写 Shell 启动文件、不设置系统代理。缺件或校验失败时停止，不联网补装。没有已保存的节点配置时，`mihomo.service` 只启动面板，仅监听 `127.0.0.1:9090`，不开 `7890` 或 TUN。回车跳过订阅或拒绝应用会保留面板和原代理，不重启 Paseo、Magpie。已有其他配置时不自动覆盖或启用。摘要核对服务进程和 `/ui/` 响应后才显示面板地址。

首次完成页先给出 `opencode` 开发入口，再检查服务。Paseo、Magpie 仅在相应服务和端口就绪时列出地址；未就绪时按提示复查。密码、密钥和带密钥的链接请勿转发。页末列出显式查看凭据及常用管理命令。

向导只向终端入口报告本次是否选装面板，不传递密钥。首次配置或手动选 `1 → 3` 后，面板就绪时才在 `agent` 前台终端回显 Zashboard 密钥；普通登录和 `just -g services` 不回显该密钥。可用 `just -g passwd zashboard show` 查看。真实密钥仅保存在本机 `~/.local/share/debian13-agent/mihomo/config.yaml`，成功应用订阅后会更换。`just -g passwd zashboard reset` 可在纯面板或代理运行时单独换密钥，重启 Mihomo 并核实控制器，不重新编译订阅。

订阅配方复用镜像的 `clash` 入口，不注册第二套服务。订阅和缓存保存在 `~/.local/share/debian13-agent/clash-for-linux/runtime/`，含私密数据。向导可输入 HTTP(S) 订阅链接、WSL 路径或 Windows 盘符路径，确认后启用 `default`。`just -g proxy sub add 工作` 添加并直接启用命名订阅，`just -g proxy sub list` 查看，`just -g proxy sub use 工作` 切换，`just -g proxy sub update` 刷新当前订阅，`just -g proxy select` 选择节点。在线订阅仅在添加或刷新时拉取，切换时使用缓存；本地文件须保留。外部规则、远程提供者和节点探测仍可能联网。仅使用可信订阅，不将含口令的 URL 写在命令行。

Windows 模式由 `11.proxy-wsl.sh` 和用户环境生成器动态识别 NAT 网关，保留显式代理变量。无代理与 Mihomo 模式都跳过 Windows 片段。确认切换到无代理或 Windows 模式会停用 Mihomo 和面板。切换会重启运行中的 Paseo、Magpie，请先保存工作。若从 Windows 代理切至无代理后服务刷新失败，运行 `just -g proxy setup` 选 `1` 并确认重试；即使没有 Mihomo 也可重试。成功后清除状态目录的 `proxy-off.pending`，正常重复选择仍不重启服务。已运行的共享 OpenCode 可能仍用旧代理；如需刷新，先协调会话并保存工作，再仅重启本实例，用 `just -g service opencode status` 复查。编程工具安装后在终端自行登录，保存工作并重启 Paseo 后使用新 provider。

母版只从固定模板生成 `~/.local/share/chezmoi`，不含 `.git`。新版母版的 `just -g init` 首次向导在本地 `stable` 备份出厂配置，符合条件时追加本轮代理、编程工具和插件选择；另从系统 Bundle 导入最新含 18 项公开模板的 `latest`，不设置远端。`just -g config history` 查看工作分支提交和时间（旧版为 `main`）及官方合成提交号，`just -g config diff` 列出受管差异，`just -g config restore` 经 `yes` 确认后从**当前本地来源**恢复，不回退 Git 历史或重启服务。重复初始化不会备份后续个人改动。不要直接 `chezmoi apply` 覆盖 Paseo 运行时认证。

[白名单](../assets/setup/managed.py)的 31 项包括 Zsh 两个入口及 11 个片段、Powerlevel10k、tmux、全局 justfile、npm/Bun/uv/pip/mise 配置、Paseo 非认证配置、Magpie 设置和插件清单、代理选择、五个用户服务单元及 `agentapps.slice`。个人内存偏好、OpenCode 配置、Magpie Library、服务注册、密码、订阅、密钥、登录态及运行数据不受管。全局配方损坏时，以 `agent` 运行 `/usr/bin/just --no-dotenv --justfile /usr/local/share/debian13-agent/instance.just config-restore`，先核实来源和差异。系统配方不从用户来源恢复。

### Zsh 分段与按文件恢复

`.zshenv` 仍只负责基础路径，非交互命令不加载交互片段。交互式 [`.zshrc`](../assets/base/zshrc) 保留两阶段加载，**编号不是跨阶段的执行顺序**：

- 不依赖 Zinit：先 `01.core.sh`（历史）、`80.completion.sh`（补全和键位），再判断代理模式。通用组按文件名加载 `00.helper.sh`、`10.path.sh`、仅 Windows 模式的 `11.proxy-wsl.sh`、`20.mise.sh`、`40.mise-pnpm.sh`、`50.aliases.sh`（空预留）及用户自备的 `99.local.sh`。随后 `12.proxy-mihomo.sh` 只在 Mihomo 模式导入代理，所有模式均做 PATH 去重；`85.login.sh` 保留原前台登录、账号、改密和初始化检查。
- Zinit 加载成功后才加载 `*.zshrc`，包括 `90.theme.zshrc`。Bash 不加载这两组。

原来内联的 `01`、`80`、`12`、`85` 固定读 `~/.config/zsh/`，阶段标记防止旧入口误执行，通用遍历跳过已安排的同一文件。通用组及主题仍读 `${XDG_CONFIG_HOME:-$HOME/.config}/zsh/`，只取该目录的普通文件。个人扩展可以自行放在这里的 `99.local.sh`，不要再手动 `source`。项目不创建、不纳管、不升级、不恢复它。

`99.local.sh` 不保证是最后一步。在这里导出任一大小写的 HTTP、HTTPS 或 ALL 代理变量（包括空值），Mihomo 阶段就不会自动注入代理。已导出 `NO_PROXY` 或 `no_proxy` 时也不会补默认回环绕过项或另一种大小写。需要保留本地绕过时请自行保留 `localhost,127.0.0.1,::1` 及其他已有规则。用户服务从管理器环境和独立生成的环境文件取值，不自动导入终端的个人设置。

`just -g config restore 20.mise.sh 40.mise-pnpm.sh` 只核对这两个文件，`just -g config restore zsh` 选择全部 13 个官方 Zsh 文件（不含独立的 `.p10k.zsh`）。只接受 `just -g config` 列出的精确文件名或 `zsh`，不用路径或通配符。平铺 `config-restore` 接受相同参数。无参数仍核对全部受管项。确认前核对入口和片段是否配套，尤其不要只把新入口恢复到缺少片段的旧环境。新开终端验证。

### 应用组内存与交换额度

这是**本实例应用组的合计预算**，不是 Windows 主机内存档，也不是每个会话各有一份。以 Debian `/proc/meminfo` 的 `MemTotal` 判档，不看瞬时空闲量。标称 8 GiB 给内核保留量留出 512 MiB 容差，实际以 **7,864,320 KiB（7680 MiB）** 为界：

- 低于该值：`MemoryHigh=60%`，`MemorySwapMax=512M`。
- 达到或高于该值：`MemoryHigh=80%`，`MemorySwapMax=1024M`（1 GiB）。

例如 Windows 主机 16 GiB、WSL 配额 6 GiB 时通常属于低档；WSL 配额为 8 GiB 且 Linux 可见至少 7.5 GiB 时属于高档。阈值是对标称配额的近似，不读取或改写 `.wslconfig`。同一 WSL 2 VM 的其他发行版仍会竞争内存和交换空间。

`MemoryHigh` 由 systemd 按可见物理内存折算，不是父组余额的百分比。超过阈值会加强回收并拖慢组内任务，仍可能继续增长；不保证给 Windows 留出固定余量。没有另设 `MemoryMax`、自动杀进程或常驻监控。交换额度用绝对值，既不预留也不创建 Swap；实际可用量还受 `SwapTotal`、祖先限制和其他负载影响。即使没有 Swap，文件页反复读入也可能导致卡顿。过低的比例会增加回收，过低的交换额度可能让内存更早耗尽，系统原有的 OOM 机制仍然有效。

```bash
just -g memory             # 查看帮助，不更改设置
just -g memory status      # 对照目标、实际阈值与当前用量
just -g memory limits      # 查看控制器、祖先限制和本组实际值
just -g memory top         # 三个服务按组内存占用排序，不显示命令行
just -g memory pressure    # 内存和 I/O 压力快照、累计事件
just -g memory high 75     # 只覆盖软比例，整数 1–100，不带 %
just -g memory swap 256M   # 只覆盖交换上限；也可填 1G 或 0
just -g memory reset       # 清除两项个人覆盖，恢复自动分档；auto 同义
```

`swap` 接受 `0` 或无前导零的正整数加大写 `M` / `G`，最大 `1024G`，按 1024 进制。`0` 只限制本组新增换出，不会关闭 VM 的 Swap。两项覆盖独立保存在 `~/.config/debian13-agent/memory.json`；未指定的项仍跟随档位。`config restore` 不重置偏好。遇到不认识或损坏的配置，启动时保留原件并按自动模式计算，写入和重置会拒绝覆盖，请先核实文件来源。

**保存不主动重载、重启或迁移进程。** 用户管理器下次启动或重载时重新计算，其他操作引发的用户单元重载也可能使设置提前生效。新开终端不等于冷启动。请先保存工作、协调正在使用服务的会话；如需重启，仅针对本实例，之后用 `status` 核对内核实际值。调整 Windows 配额后需等共享 VM 真正采用新容量。已有实例不会因仓库更新自动获得这些入口。

范围包括本镜像用户单元启动的 Paseo、按需启动的共享 OpenCode、Magpie 和仍在各自组中的后代，包括直接派生的本地工具和内置终端。不提供任务级隔离，也不保证 Paseo 主进程优先。外部启动后借用的 OpenCode 不迁组，不能假定 Winc、普通终端、容器或远端 MCP 受控。`top` 中服务缺失可能是未启动或在组外。首次设置保留限时只读检查，正常时不输出；读不到控制文件、偏好异常、限额不匹配或超时时提示复查，不阻塞初始化。

### 实例常用命令

系统层通过 Debian 13 APT 安装 `just`，应用层把[实例命令模板](../assets/base/instance.just)装入 `agent` 的 `~/.config/just/justfile`，并纳入副本自己的 chezmoi 出厂配置。装配时以 `agent` 身份用镜像内的 `just` 检查首页、`memory` 和 `passwd magpie` 分组帮助，不执行凭据操作。旧系统层缺少 `just` 时需更新系统层，不能只替换模板。

层级命令使用 just 1.40 已有的位置参数和 `[no-cd]`，不依赖新版模块语法。路由只把完整动作映射到固定系统模板中的原配方，参数按原样分开传递。修改用户配方不会改变系统模板或登录钩子。

以 `agent` 在任意目录运行 `just -g` 查看一屏常用入口和分组；`just -g list` 查看完整分层清单，`just -g --list` 保留 just 原生配方列表。分组或子组不带动作时只显示本层帮助，不进入交互。旧扁平名称仍兼容。`-g` 指定用户全局命令，不与项目的 `justfile` 合并，也不需要 Shell 别名。这里的命令操作**真实实例**，与仓库中的 `just preview` 不同。

```bash
just -g init             # 继续未完成的账号与首次配置
just -g services         # 服务、端口和网页入口，不回显密钥
just -g setup            # 配置中心
just -g passwd                # 凭据分组帮助
just -g passwd magpie         # Magpie 子组帮助
just -g passwd magpie show    # 显式查看，注意终端保密
just -g proxy sub list        # 查看 Clash 订阅
```

改密复用原工具的交互提示，不在命令行传密码或密钥，也不代替首次登录的强制设置。Linux 账号改密、关闭登录回显、重置面板密钥与订阅操作见[快速开始](common/快速开始.md#修改初始密码和密钥)。

下表列出实例管理入口，命令均加 `just -g` 前缀。完整参数和用途可运行 `just -g list` 查看。

| 原入口或用途 | 实例配方 |
| --- | --- |
| 首次引导、帮助和配置中心 | `init`、`help`、`setup` |
| 本地 chezmoi、代理及工具状态 | `config status`、`config diff`、`config history`、`config restore` |
| 代理、编程工具、输入法与应用启动 | `proxy setup`、`config coding`、`config input`、`config run` |
| 用户管理器、服务摘要及单元详情 | `service manager status`、`service manager start`、`services`、`service status` |
| [应用组内存与交换额度](#应用组内存与交换额度) | `memory status`、`memory limits`、`memory top`、`memory pressure`、`memory high`、`memory swap`、`memory reset` |
| OpenCode 共享服务与 MCP | `service opencode status`、`service opencode ready`、`service mcp list`、`service magpie library`、`service magpie instructions` |
| Paseo、Magpie 服务与网页 | `service paseo restart`、`service magpie restart`、`service magpie open` |
| Linux 密码、应用凭据与登录回显 | `passwd agent change`、`passwd root change`、`passwd paseo show`、`passwd paseo change`、`passwd paseo hide`、`passwd magpie show`、`passwd magpie change`、`passwd magpie hide`、`passwd zashboard show`、`passwd zashboard reset` |
| Clash 订阅、节点和路由 | `proxy sub add`、`proxy sub file`、`proxy sub list`、`proxy sub use`、`proxy sub update`、`proxy select`、`proxy mode`、`proxy on`、`proxy off` |
| Windows 互操作和 WSLg 恢复 | `recover windows bind`、`recover windows rebind`、`recover wslg check`、`recover wslg restart` |

不经用户全局配方的入口：Windows 首次绑定、无法进入实例时的 root 救援、系统登录钩子、服务内部调用和首次完成向导时的凭据展示。它们保留固定程序、专用参数及原身份检查。直接运行 `opencode`、登录供应商、执行项目自己的 `just` 和维护者的构建验收命令不属于实例管理。

### 中文输入法（仅联网选装）

首次向导的第三步或配置中心选项 `6` 可安装 Fcitx5 + Rime。回车跳过，不安装软件包、不启动服务。选装时先提示更新索引，再提示安装中。APT 使用 `-qq -y`，保留密码提示和错误输出。若账号已加入 `sudo` 组但终端仍在使用旧组列表，仅在执行 APT 的子进程中用 `sg sudo` 刷新组身份，仍由 `sudo` 验证 `agent` 密码。失败时从 Windows 新开 WSL 会话，运行 `just -g config input`。APT 成功后若后续步骤失败，不卸载已装软件包。

- `1`：简体拼音（`luna_pinyin_simp`）。
- `2`：万象标准版和简体拼音。额外从 [CNB](https://cnb.cool/amzxyz/rime-wanxiang) 获取方案和语法模型，校验失败不切换来源。只在全新或空的 Rime 目录部署，不覆盖已有词库。想用万象请首次就选 `2`。

两产品母版不预装 GUI 或 Chromium。若用户自行准备了支持 X11 输入法的 GUI 应用，可用 `just -g config run` 后接该应用的实际命令。保留 WSLg 不代表预装了可用的 GUI 应用。

此入口按需启动 Fcitx5，只为目标应用设置输入法变量，不改 Windows 或全局 Shell 配置。已运行的单实例应用需先自行保存、退出再打开。按 `Ctrl+Space` 或 `Ctrl+Alt+Space` 切换，用 `nihao` 检查能否提交“你好”。两产品输入法及 GUI 路径仍需分别实机验证。

构建和归档验收使用[随源码保存的五份 Fcitx5 偏好模板](../assets/setup/fcitx5/templates/)，不使用个人 systemd 单元、运行数据或旧版万象准备脚本。偏好仅缺失时写入，用户词库不进入出厂快照。

### 浏览器调试

两产品三档按锁装配 Lightpanda 1.0.11（AGPL-3.0），用于无头 CDP/Playwright 自动化，不纳入公开瘦种子。它不自启、有兼容性限制，并非图形浏览器；以下上游用法及兼容性在真实 WSL 环境尚未实测：

```bash
LIGHTPANDA_DISABLE_TELEMETRY=true lightpanda serve --host 127.0.0.1 --port 9222
```

仅监听实例回环地址，不将调试端口暴露到网络；仅在可信环境按需运行。

在 Debian 或 Ubuntu 的 WSL 实例启动项目开发服务，先确认服务在 WSL 内可用。人工可视化在 Windows 宿主浏览器访问 `http://localhost:<端口>` 并按 `F12`；例如服务监听 `127.0.0.1:5173` 时，在 Windows Chrome 打开 `http://localhost:5173/`，刷新后查看“控制台”和“网络”。按实际服务替换端口和路径。此方式依赖 `localhostForwarding=true`；若只有 Windows 无法访问，先核对监听地址、端口占用和 WSL 的 localhost 转发。不要擅自更改现有 WSL 配置，无需启用远程调试端口或接入 MCP。

此方式使用 Windows 输入法，不依赖实例内的 Chromium 或其沙箱包，也不替代 WSLg 图形应用的验收。该路径尚未在真实环境验收。见 [Ubuntu 发行版说明](distributions/ubuntu-24.04.md#网页调试)。

