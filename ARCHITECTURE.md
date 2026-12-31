# WSL Agent Image 整体架构

[项目首页](README.md) · [构建指南](BUILD.md) · [Windows 入口模板](docs/common/请先阅读.md)

项目交付的是一份**未初始化的 Linux 文件系统**和一套**在 Windows 上运行的部署工具**。两者放在同一目录，但生命周期不同：改向导或使用说明不需要重建 RootFS；改镜像内的程序、服务或出厂配置才需要重新构建。已经导入的实例不会随交付包更新。

## 发行版与产品身份

项目目录名不决定实例身份。`build.sh` 从首参数选择目标，默认 `debian-13`；`lib/targets.py` 给出跨阶段的产品名、运行时路径、标记与锁文件约定。系统层按该选择检查 OS 和架构，使用各自的 APT 源、签名信任根及独立缓存。应用层再次核对 OS 和用户。`image.py` 使用同一目标核对归档、展开向导和说明、绑定升级程序；目标不是从待验归档名猜测的。

下图和后续既有运维示例对应 Debian 13 Full，除非另有说明。Ubuntu 24.04 的 `ubuntu2404-agent` 有独立的基础归档、系统锁、静态工具锁和缓存。内部 `audit-noble` 和正式 `locked` 阶段在私有 staging 中验证系统包、工具和应用装配，再由 `team.py` 安装相应档位配置并以普通用户检查 `just -g` 导航。前者不写产品标记、不封包；后者成功收尾才写标记，供锁定复现时封包和验收。Ubuntu 不开放滚动构建，不能切换到 Debian 的基础镜像或锁；[17 件内部试装包](BUILD.md#ubuntu-完整试装包与复用)使用独立的 Ubuntu 便携 Zed 绑定。

两产品三档均按锁装配 Lightpanda 1.0.11（AGPL-3.0），不放入公开瘦种子。[断网 Core 客体](docs/maintainers/TESTING.md#断网-core-浏览器功能验收)已验证版本、回环页与 Playwright CDP，真实 WSL 环境尚未实测。母版不预装 GUI 或 Chromium，Windows 宿主浏览器可通过 localhost 和 F12 调试，见[操作及验证边界](docs/INSTANCE.md#浏览器调试)。旧归档和已导入实例不会自动改变。

## 从源码到实例

```mermaid
flowchart TD
    subgraph build["Linux amd64 构建机"]
        locks["源码、版本锁、模板"] --> fetch["联网获取输入并构建应用"]
        fetch --> assemble["断网装配 Debian RootFS"]
        assemble --> pack["image.py 封包与离线验收"]
        tools["Windows 向导、附件清单、用户文档"] --> pack
    end
    subgraph delivery["交付目录"]
        pack --> archive["files/debian13-agent.tar.gz"]
        pack --> wizard["Prepare-WSL.bat / .ps1"]
        extra["另备的 MSI、Dashboard ZIP 和可选附件"] --> wizard
    end
    subgraph windows["Windows 用户电脑"]
        wizard -->|"选 2，检查 WSL 2"| dashboard["WSL Dashboard"]
        archive -->|"用户选择本地 RootFS"| dashboard
        dashboard -->|"手动导入"| instance["debian13-agent 实例"]
        wizard -->|"选 3，确认启动方式"| bind["绑定或复核 Windows 系统目录"]
        bind --> instance
        instance --> terminal["首次交互终端：改密与配置"]
        instance --> services["systemd 用户服务：Paseo、Magpie"]
    end
```

图中构建流程对应 `build.sh --reproduce`，输出 10 件基础文件。宿主 Docker 提供构建环境，交付物是 WSL RootFS，不是 Docker 镜像。Dashboard 负责导入；向导负责准备 Windows 环境和启动入口。用户也可以只选 `4` 解压工具，不经过导入流程。

`--reproduce-full` 在 Linux 应用构建前用独立容器准备 7 件附件。6 件可按锁下载；第七件必须是[单独制作并审核](BUILD.md#自行制作同版-zed-便携包)的目标产品 Zed 便携 ZIP。`--windows-offline` 只让这个准备容器断网。断网装配阶段将附件附加到基础包并检查最终 17 件。Ubuntu 也可以用 `image.py reuse` 核验并复制可信归档，从当前源码生成 10 件基础包，再用 `lib/windows_assets.py attach` 补齐；这条路径不重建或更新归档内容。

## 构建侧：哪些输入决定镜像内容

| 职责 | 源码入口 | 负责的内容 |
| --- | --- | --- |
| 调度与隔离 | [build.sh](build.sh)、[lib/reproduce.sh](lib/reproduce.sh) | 检查输出路径、锁定下载缓存，分开执行断网预检、联网构建和断网装配。 |
| 固定输入 | [lib/reproduce.py](lib/reproduce.py)、[lib/app_inputs.py](lib/app_inputs.py) | 按摘要获取官方基础归档、系统包、应用和可选组件；按各自的 npm 锁构建 Paseo 和 DSH。 |
| 系统层 | [lib/base.sh](lib/base.sh)、[assets/base](assets/base/) | 在隔离的挂载命名空间和 chroot 中安装系统软件，创建 `agent`，设置 WSL、DNS、登录入口和镜像标记。 |
| 应用与受管模板 | [assets/apps/provision.py](assets/apps/provision.py)、[lib/team.py](lib/team.py) | 装配运行时、开发工具、服务、技能、配置模板和选装附件。不复制构建者的 home。 |
| 交付与检查 | [image.py](image.py) | 从干净 RootFS 生成归档，检查账号、权限、模板和残留状态；把 Windows 脚本、清单和文档放在归档外。 |

应用版本与来源见[应用制品说明](assets/apps/README.md)，可选组件与许可见[组件说明](COMPONENTS.md)。构建和验收共用本目录的 [WSLg 恢复脚本](assets/base/wslg-restart) 和 [Fcitx5 模板](assets/setup/fcitx5/templates/)。更新它们时一并核对[来源记录](SOURCES.md)。

### 系统基线与应用配置的边界

**每个发行版维护自己的系统锁，不按应用配置（Profile）分叉。** [Debian](lib/system.lock) 和 [Ubuntu](lib/system.ubuntu-24.04.lock) 都固定预装 Docker CE、CLI、containerd、Buildx 和 Compose。镜像内的 `docker.service`、`docker.socket`、`containerd.service` 默认不自启；首次改密只给 `agent` 开通 `sudo`，不自动加入 `docker` 组。这样各应用配置可共用同一发行版的系统包和验收规则，也都承担 Docker 的空间占用和安全更新成本。

| 选择 | 决定什么 | 当前边界 |
| --- | --- | --- |
| 应用配置（Profile） | RootFS 实际带哪些应用、配置和选装材料 | `core` 保留 Shell 和通用语言工具；`agent` 增加独立 OpenCode、RTK 和离线 Codex 选装；`full` 为兼容默认配置。精简档不含 Paseo、Magpie、Mihomo、共享服务或官方模板历史。 |
| 实例选装与启用 | 已导入的副本安装或启动什么 | 只可选装该档位已带的材料；跳过安装不会缩小归档。Full 包含 Codex、AGY、Mihomo 等材料；预装插件出厂全关，首次向导第四步默认选中四款 Magpie 插件，Better Paseo 默认关闭。 |
| Windows 交付规格 | 归档外带哪些文件 | 10 件基础包不是 Core，17 件完整包也不代表另一套 Linux 应用。Zed 是可选启动入口，但当前完整包仍须配齐对应产品的附件。 |
| 构建后端 | 如何装配和验证同一份内容 | 默认锁定复现使用宿主 Docker；另有[受限的无特权归档装配](BUILD.md#受限无特权归档路径)，不改变镜像内 Docker 的预装策略。 |

**内部基线不是 Core 产品。** 已有按发行版生成、核验和消费锁定系统基线的接口，绑定基础归档、系统锁和配方，使用独立可信摘要；详见[锁定系统基线](BUILD.md#锁定系统基线)。它与 Debian 的滚动系统缓存、Ubuntu `reuse` 的最终母版均独立。应用输入由 `lib/profiles.py` 按档位选择，缺少未选组件不应迫使获取它们；各档仍需装配、保留首次登录引导并分别验收。

受限归档路径接受同产品、可信且未初始化的 Core 成品，也可从瘦种子装配：[Debian 13 提供已登记的公开种子](docs/maintainers/PUBLIC-CORE.md#补齐缓存并离线装配)，[Ubuntu 24.04 仅使用自建的本地种子](BUILD.md#ubuntu-本地瘦种子)。登记记录、瘦种子归档和完整 Core 归档的摘要不可混用，账号创建前的系统基线不能作为种子。

通过独立摘要和当前源码校验后，按锁从只读缓存重建所选档位的应用与模板，保留系统、账号和 WSL 状态，不安装新系统。Full 另使用独立摘要绑定的共享运行层；Core、Agent 不接受该层。运行层只用本地锁定输入，在受限隔离中禁用 npm 生命周期，Better Paseo 使用已审固定配方，不使用旧 Full。静态验收不等同 Docker 动态导航或 WSL 服务实测；历史装配结果及限制见[Debian 实测范围](docs/maintainers/PUBLIC-CORE.md#实测记录与已知限制)。

### 默认组件清单

[清单](tests/default-components.json)描述完整默认配置中的关键组件，供[离线测试](tests/test_default_components.py)与现有锁、安装声明和默认配置交叉核对。它不记录第二套版本或摘要，不参与构建、封包或升级；选材由 `lib/profiles.py` 定义。

清单把预装、离线选装材料和默认启用状态分开记录。例如，Paseo 和 Magpie 的用户服务有自启链接，但 Paseo 还要等首次改密完成。`integrations` 记录本项目的集成关系，不是启动顺序或上游程序的最低依赖：OpenCode 共享服务探测使用 Paseo 附带的客户端，技能链接指向 Magpie 库。

从仓库根目录运行 `python3 -B -m unittest discover -s tests -p 'test_default_components.py'`。检查通过只说明源码声明一致，不证明缓存齐备、服务已运行或其他组件组合可用。

## 交付侧：什么可以分开更新

- **Linux 母版**：`files/debian13-agent.tar.gz` 是导入源，不是运行中的磁盘。每次导入都生成独立实例。不要把已登录、已配置或用于验收的实例导出为下一版母版。
- **Linux 选装源**：`lib/team.py` 按[组件锁](components.lock.json)和档位装入 RootFS，用户按需选装；Core 不带这些选装源，Agent 仅带 Codex，Full 带完整选装源。它们不计入 7 件 Windows 向导附件。
- **Windows 向导**：[BAT](Prepare-WSL.bat) 只启动同目录的 [PowerShell 脚本](Prepare-WSL.ps1)。菜单和用户配置留在原窗口；查询组件、安装、启动 `vmcompute` 等需要权限的动作按需单独请求 UAC。选 `1` 只检查，选 `2` 会在打开 Dashboard 前确认主机计算服务运行。
- **附件**：交付的 `files/packages.json` 存放版本和摘要，PowerShell 脚本绑定其 SHA-256。Debian 使用源码 [packages.json](files/packages.json)；Ubuntu 在此基础上合入独立已审的 [Zed 增量](files/zed.ubuntu-24.04.json)生成统一清单。MSI、Dashboard、Zed 和 Windows Terminal 附件不在 Linux 母版中。选 `4` 与正常部署、启动流程复用脚本旁的便携目录。在线 [update_packages.py](update_packages.py) 换包仅限 Debian，不能只改 JSON。
- **命令升级附件**：Full 的[生成器](lib/upgrade_payload.py)包含 13 个专属系统组件、18 对配置和公开模板 Bundle；Core、Agent 则只更新精简系统命令。附件按发行版与档位绑定，选项 `5` 向所选实例传输已校验字节；详见[升级约束](docs/maintainers/UPGRADE.md#精简档升级)。
- **Shell 拆分**：旧提交不补写 Zsh；旧出厂摘要与独立模板匹配后，先装片段再切换 `.zshrc`。原内联片段由新入口按阶段启用，旧入口的通配遍历不会执行其功能。[加载与恢复](docs/INSTANCE.md#zsh-分段与按文件恢复)区分固定的交互逻辑、用户配置目录和依赖 Zinit 的主题。`99.local.sh` 仅由用户维护。
- **配置和历史**：`stable` 是本地工作分支，`latest` 是独立的官方模板分支。升级不在用户仓库运行 Git。[策略](lib/upgrade_policy.py)以系统保管的上次官方快照为基线，分别合并来源和活动文件，不从用户仓库提取可信输入。先发布业务文件，再发布对象、引用，复验后更新系统 Bundle。中断时按私有事务记录验证连续进度，详见[恢复边界](docs/maintainers/UPGRADE.md#旧实例离线升级命令)。
- **文档**：[渲染器](lib/delivery_docs.py)按档位选择[完整模板](docs/common/)或[精简模板](docs/lean/)，将 `请先阅读.md` 放在交付根目录，其他三份放在 `files/`。四份文档不在五项 SHA-256 清单内，封包测试单独检查内容与链接。

## 实例侧：账号、配置和服务

[wsl.conf](assets/base/wsl.conf) 启用 systemd，默认用户为 `agent`。Windows 互操作保持开启，但 `appendWindowsPath=false`，不把宿主机整段 `PATH` 带进 Debian。镜像只为 `wsl.exe`、`powershell.exe`、`cmd.exe`、`clip.exe`、`explorer.exe` 提供独立命令入口，不复制 Windows 程序。这只影响按名称查找命令，不限制通过完整路径执行其他程序。

**挂载由 WSL 负责，绑定由实例负责。** 母版中的五个 `/usr/local/bin` 符号链接共用 `/etc/debian13-agent-windows-root`，母版本身不保存它指向哪台机器的哪个目录。选 `3` 并确认启动方式后，向导从 Windows 获取当前系统目录的父目录，作为单个参数传给实例里的[绑定程序](assets/base/debian13-agent-bind-windows)。它用 `wslpath -u` 转换路径，核对五个目标后建立共用链接。这样无需假设系统在 C 盘，也不用扫描其他磁盘。再次启动时相同路径无需改写；换了系统目录或挂载位置要按随包说明[显式重绑](docs/maintainers/WINDOWS-WIZARD.md#启动与便携工具)。

导入本身不会设置密码。首次登录的系统钩子固定调用 root 持有的 [init 配方](assets/base/instance.just)，`agent` 手动执行 `just -g init` 也进入同一[终端入口](assets/base/debian13-agent-terminal)。它识别前台交互会话，`agent` 通过 `wsl.exe` 在当前副本内发起初始化。因此这个入口必须在首次改密**之前**可用。[初始化程序](assets/base/debian13-agent-init) 核对实例、加锁并引导设置 `root` 和 `agent` 的密码。完成后才给 `agent` 授予 `sudo` 组权限。编辑器后台探测不应抢占初始化。

Full 之后用 `just -g setup` 进入[配置中心](assets/setup/debian13-agent-setup)管理代理、编程工具、中文输入法和预装插件，使用本地 chezmoi 管理指定配置。精简档使用独立入口，不带 Full 的服务和配置历史；见[实例手册](docs/INSTANCE.md#档位与实例命令)。镜像自带的安装源不代表已启用相应功能。

| 实例内入口 | 调用关系 | 检查方法 |
| --- | --- | --- |
| [Paseo](assets/apps/paseo.service) | 用户服务监听 `127.0.0.1:6768`，服务启动时为本实例初始化凭据。 | 在 Debian 运行 `just -g services`，在 Windows 打开 `http://localhost:6768/`。 |
| [Magpie](assets/apps/bridge.py) | [用户服务](assets/apps/magpie-windows-web.service) 提供 Web 界面 `3431` 和本地网关 `3426`。 | `just -g service magpie open` 打开含密钥的链接，不要转发。 |
| [OpenCode 共享服务](assets/apps/debian13-agent-opencode.service) | Paseo 在改密检查后优先发现现有服务，未发现时按需启动官方服务并等待就绪；失败时不阻断 Paseo 原生选择。 | `just -g service opencode status` 只检查发现结果；[接入和恢复](docs/INSTANCE.md#paseo-与终端共享-opencode)须另验。 |
| [OpenCode MCP](assets/apps/opencode.json) | 通过 `127.0.0.1:3426/mcp/magpie/hub/opencode` 连接 Magpie，再路由到 GitHub、Context7、Exa。 | 在项目目录用 `just -g service mcp list` 检查本地连接；远端授权和网络需要另验。 |

这些服务由实例管理，不依赖 Dashboard 一直打开。Windows 的 `.wslconfig` 则属于当前 Windows 用户，可能影响其所有 WSL 2 发行版。详见[首次登录](docs/INSTANCE.md#首次登录与用户配置)、[资源与网络](docs/INSTANCE.md#windows-资源与网络)和[实际导入验收](docs/maintainers/TESTING.md#验收最终交付包)。

### 应用组预算的加载顺序

镜像将 [agentapps.slice](assets/setup/agentapps.slice) 与三项服务单元一同装入用户配置和本地 chezmoi 来源。`Slice=agentapps.slice` 隐式要求并排在该组之后启动，不另挂自启链接。[用户生成器](assets/setup/60-debian13-agent-memory)仅为 UID 1000 运行，在用户管理器启动或重载、加载单元之前执行，向普通优先级运行目录写 `agentapps.slice.d/00-debian13-agent.conf`。不会等到首次登录，因此同时覆盖 linger 提早启动的 Magpie、改密后补启的 Paseo 和按需启动的共享 OpenCode。生成器不启动服务、不调用用户总线；失败时单元模板仍有 60% 和 512 MiB 的保守默认值。

[预算计算](assets/setup/memory_policy.py)按 `MemTotal` 在 7680 MiB 处分档，低档 60% / 512 MiB，高档 80% / 1024 MiB；个人偏好逐项优先，使用带格式标记的独立文件，既不写入模板，也不随 `config restore` 回滚。运行目录由 systemd 重建，不持久化探测结果。用户另设的单元覆盖及祖先限制可能改变实际效果。首次服务摘要以 `agent` 限时调用[只读检查](assets/setup/memory_report.py)，核对预期路径下的实际控制文件，不把静态委派声明视作已生效。详见[操作与边界](docs/INSTANCE.md#应用组内存与交换额度)。
