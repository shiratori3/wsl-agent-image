# 贡献与维护指南

从源码根目录运行本文链接中的命令。本项目有权授权的自有源码采用 [Apache-2.0](LICENSE)。引入或修改第三方内容时，记录来源、修改和适用条款，保留上游许可与通知。镜像和附件须另按[来源与许可范围](SOURCES.md)复核。

## 先找对应的改动入口

| 修改内容 | 维护位置 | 首先检查 |
| --- | --- | --- |
| 新镜像与版本锁 | [构建](BUILD.md)、[输入清单](COMPONENTS.md) | 两目标的静态预检、上游来源、锁和许可证 |
| Debian 公开瘦种子 | [缓存与离线装配](docs/maintainers/PUBLIC-CORE.md#补齐缓存并离线装配)、[投影与发布](docs/maintainers/PUBLIC-CORE-MAINTAINER.md#信任与投影)、[历史审核记录](docs/maintainers/audit/debian-core.md) | 已有公开登记；变更时复算系统、源码和应用清单，增量审核差异；单人维护者核准并固定提交、配方、归档和回读证据，不用私有 CI 的审批代替 |
| Ubuntu 本地瘦种子 | [本地装配](BUILD.md#ubuntu-本地瘦种子)、[源码审计](SOURCES.md#ubuntu-本地使用与源码审计) | 核对自建 Core 与投影归档各自的摘要，保持公开登记表为空，不发布种子或源码附件 |
| 服务、首次登录与网络 | [实例配置](docs/INSTANCE.md)、[架构](ARCHITECTURE.md) | 预览、首次登录与冷启动的区别、默认网络请求 |
| Windows 菜单和附件 | [模块与组装](docs/maintainers/WINDOWS-WIZARD.md#组装单脚本)、[预览](docs/maintainers/PREVIEW.md)、[换包](docs/maintainers/WINDOWS-WIZARD.md#维护者更换安装包) | 编辑模块，重新组装并运行 `--check`；核对普通与提升窗口、清单绑定、取消和退出码 |
| 旧实例迁移 | [升级](docs/maintainers/UPGRADE.md) | 配置合并、直接覆盖范围、两个产品的独立摘要 |
| 文档与示例 | [文档维护](#文档维护) | 源码链接、交付链接和渲染结果分开检查 |

使用[独立工作目录](BUILD.md#临时输出与正式交付)。不把缓存、安装包、订阅、登录后实例或测试夹具放进源码。提交问题时给出发行版、版本、最小复现和去敏的实际输出，先删除个人路径、会话内容、密钥和带认证参数的链接。

## 文档维护

Full 先改 [docs/common](docs/common/) 中的入口、[快速开始](docs/common/快速开始.md)和排障模板。入口放交付根目录，其余两份放 `files/`。Full 产品差异写在 [Debian 13](docs/distributions/debian-13.md) 或 [Ubuntu 24.04](docs/distributions/ubuntu-24.04.md) 的说明中，按 `--distro` 只装配其中一份为 `files/发行版说明.md`。Core 和 Agent 使用 [docs/lean](docs/lean/) 的四份模板，保持同样布局。操作所需的参数和风险留在操作旁。链接和锚点按**最终交付目录**写，不按源码目录写。

[文档渲染器](lib/delivery_docs.py)从[目标元数据](lib/targets.py)取得 `{{title}}`、`{{slug}}`、`{{archive}}`（含 `files/`）和 `{{prefix}}`（实例名去掉 `-agent`），从目标清单的便携 ZIP 名取得 `{{winc_dir}}`（ZIP 文件名去掉 `.zip`）。Windows 显示路径和 PowerShell 命令用同一归档路径派生的 `{{win_archive}}`（含 `files\`），Markdown 链接仍用 `/`。

专属说明开头的单行引用通过 `{{notice}}` 显示在三份通用文档中。不要用全局替换、HTML 注释或另一份提示文件实现产品差异。

文档不在五项摘要中。按[开发验证](docs/maintainers/TESTING.md#开发验证)核对两个产品渲染后的四份正文、相对链接和锚点，完整包验收再逐字节对照。只改文档不必重建 RootFS。换包工具仅在 Winc 文件名变化时同步 Debian Full 候选说明。旧交付按当时源码验收，只在有权操作时装配并复验新副本。

首页、根目录指南、`docs/INSTANCE.md` 和 `docs/maintainers/` 不随交付包发布。渲染器按产品与档位选取模板，不枚举整个 `docs/`。调整构建入口、产物布局或首次启动流程时，同时检查对应指南和[封包测试](tests/test_image.py)。

## 验证与变更说明

先跑[离线检查](docs/maintainers/TESTING.md#开发验证)。报告具体运行的命令和结果，区分模拟、合成归档、真实构建和实机测试；不可把未运行的路径标为通过。涉及网络、系统变更、真实 WSL 或分发时，先核实操作权限及影响范围。发布前单独核对[最终交付包](docs/maintainers/TESTING.md#验收最终交付包)与第三方分发条件。
