# Linux amd64 组件来源与许可

本页记录两个目标共用的 Linux 选装源及 Ubuntu 独立工具。参阅[支持矩阵](README.md#发行版与当前状态)、[实例内的选装操作](docs/INSTANCE.md#可选组件与实例配置)和[分发前待核对事项](SOURCES.md#构建输入与分发前复核)。

根 [Apache-2.0 许可证](LICENSE)适用于本项目有权授权的自有源码和[六份附带文件](SOURCES.md#六份附带文件的许可)。下列组件各自适用上游许可与条款；即使同为 Apache-2.0，也要保留对应组件的许可、署名和适用的 `NOTICE`。可构建或可离线安装不等于获准分发整套镜像。

`lib/team.py` 按 `optional_hashes()` 生成清单并在装配时写入 RootFS 的 `/usr/local/share/<产品目录名>/optional/`。`image.py verify` 按同一份锁核验文件。Windows 交付目录[不另放 `files/optional/`](docs/INSTANCE.md#可选组件与实例配置)，与是否选择 `--reproduce-full` 无关。

[组件锁](components.lock.json)记录官方发行页、精确资产 URL、上游资产 SHA-256（`download_sha256`）、最终文件 SHA-256（`sha256`）和按标签获取的许可附件。版本不随 `latest` 移动。2026-12-15 核对了 GitHub Releases 资产页的 SHA-256；派生文件与许可附件摘要为本地计算值，不是额外的上游签名。

## Ubuntu 独立工具

仅用于 Ubuntu 24.04 amd64。Noble 的 just 1.21 不符合配方要求，也没有 `du-dust`。以下两项不进入 APT 锁；Debian 13 仍由其原有 APT 锁提供。2026-12-26 对照官方 GitHub Release API 的 `digest` 核验下载字节，并比较包内 `LICENSE` 与同标签源码。摘要用于固定内容，不等于独立的作者签名。

- [casey/just 1.60.0](https://github.com/casey/just/releases/tag/1.60.0)：`just-1.60.0-x86_64-unknown-linux-musl.tar.gz`，SHA-256 `c8f0c3c43a4ad4061857a491dce23427f2828f24cff2ebb6dd8d8024ba79a131`，另与同版 `SHA256SUMS` 一致。[CC0-1.0](https://github.com/casey/just/blob/1.60.0/LICENSE)。
- [bootandy/dust v1.2.8](https://github.com/bootandy/dust/releases/tag/v1.2.8)：`dust-v1.2.8-x86_64-unknown-linux-musl.tar.gz`，SHA-256 `4480bb9a3936f23cd9a1d5681618821f7f431ae47af0794be99f2baa5a88a60f`，本版未另附摘要清单。[Apache-2.0](https://github.com/bootandy/dust/blob/v1.2.8/LICENSE)。

[`lib/noble_tools.py`](lib/noble_tools.py) 固定来源、版本、归档、程序和许可的独立摘要。两个程序均为 x86-64 静态 PIE。无特权阶段按原文件名缓存至 `.tmp/ubuntu2404-agent-reproduce/tools/`，复制到 `inputs/tools/`。离线装配阶段只读出锁定成员，核验后写入 `/usr/bin/{just,dust}` 和 `/usr/share/doc/{just,dust}/LICENSE`。`image.py` 只对 Ubuntu 校验这四个文件的摘要、属主及权限。升级须同时复核上游资产、许可证及第三方义务；不可只改版本或从本地包自动生成信任值。

## 准备与复核

在源码根目录用 Python 3.11+ 和 curl 运行。以下步骤会联网，只准备 Linux 选装源，不生成完整的[手工构建输入](BUILD.md#构建和封包)。先确认有权获取和使用这些组件：

```sh
mkdir -p -- .tmp
work=$(mktemp -d -- "$PWD/.tmp/agent-components-XXXXXXXX")
python3 -B prepare_components.py "${work:?工作目录创建失败}" --verify-agy
```

保留 `cache/`，只在全部检查通过后生成新的 `out/`，不覆盖已有输出。再次准备时，先把旧 `out/` 移到另一个未占用的位置，保留缓存；追加 `--offline` 可禁止下载。摘要不匹配时停止，核实来源后仅隔离对应的损坏缓存，不要按失败输出自动更新锁。脚本不安装、不执行下载的程序。`--verify-agy` 额外校验 AGY 归档及 ELF，将原版归档写入 `out/`。把 `out/` 内容放入构建输入的 `components/`，包括全部许可材料。**不要分发工作目录或缓存。**

更新时逐个从锁内 `release` 对应的官方仓库选择稳定版本，核对发行页中的资产名称、架构和 SHA-256 后再提取指定普通文件；同步更新派生摘要及同标签许可、声明和源码摘要。复核新版本条款和归档结构，再用新工作目录准备，并运行 `python3 -B -m unittest discover -s tests -p 'test_*components.py' -v`。

## clash-for-linux 离线附件

完整准备默认包含 `clash_assets`。只为干净旧镜像准备新增附件时，改用 `--clash-only`（不与 `--verify-agy` 合用），可叠加 `--offline`。此时 `out/` 不含原有的 Mihomo、Zashboard 等组件，不能单独作为完整构建输入。每个键是相对 `out/` 的路径，缓存使用末级文件名；原件不展开，`sha256` 同时校验下载件和输出件。

- [wnlen/clash-for-linux](https://github.com/wnlen/clash-for-linux/tree/42c26d8ad44373980ef3e6c4113de3beedb3d876)：`clash-for-linux.tar.gz` 是该提交的原始源码快照，脚本为 MIT。快照自带 `resources/dashboard/dist.zip` 和 `runtime/geoip.metadb`，不作为本次独立锁定的面板与 GEO 来源。
- [yq v4.52.4](https://github.com/mikefarah/yq/releases/tag/v4.52.4)（MIT）和 [subconverter v0.9.9](https://github.com/asdlokj1qpi233/subconverter/releases/tag/v0.9.9)（GPLv3）分别提供 `yq_linux_amd64.tar.gz`、`subconverter_linux64.tar.gz`。`licenses/` 保留各项目许可和 subconverter 同标签源码。
- 按 `scripts/core/runtime.sh` 的目标文件名提供 `Country.mmdb`、`geoip.metadb`、`GeoIP.dat` 和 `GeoSite.dat`。锁定 [MetaCubeX 发布分支提交](https://github.com/MetaCubeX/meta-rules-dat/tree/5a44a8bcba68372f696b0a933b928137620bec17)，不用浮动的 `latest` 下载。2026-12-17 核对了这四份数据及上述两个二进制归档的 GitHub Release 资产摘要。保留缓存以防发布分支重写后旧提交不可用。`licenses/` 另附该项目 GPLv3 许可、生成流程和来源说明的[源码快照](https://github.com/MetaCubeX/meta-rules-dat/tree/d5c07fe6e90ce163e73b52e74e03965cf03b9f3a)，不代表所有上游数据均采用 GPLv3，也未验证完整构建依赖和对应源码闭包。

长期离线镜像默认不分发 `GeoLite2-ASN.mmdb`。使用依赖 ASN 的规则前，须另行准备最新数据，并按 [GeoLite EULA](https://www.maxmind.com/en/geolite2/eula) 的要求更新和处置旧版。交付前仍须确认其他数据的适用许可及 GPLv3 对应源码的提供方式。

## 输出及随附材料

- [chezmoi 2.75.0](https://github.com/twpayne/chezmoi/releases/tag/v2.75.0)：取 `chezmoi` 原文件，依赖系统 glibc。MIT，保留 `licenses/chezmoi.LICENSE`。
- [Mihomo 1.19.35](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.35)：解压 amd64 v1 的 gzip 为 `mihomo`。GPLv3，保留 `licenses/mihomo.LICENSE` 和同标签源码 `licenses/mihomo-v1.19.35-source.tar.gz`。源码包含 `Makefile` 与 `go.mod`，未核验构建所需的完整依赖闭包。向组织外提供前须按 GPLv3 第 6 节确认完整对应源码及提供方式，不能仅凭源码链接或标签归档认定已履行义务。
- [Zashboard 3.30.0](https://github.com/Zephyruso/zashboard/releases/tag/v3.30.0)：`dist.zip` 原样改名为 `zashboard.zip`，入口 `dist/index.html`。MIT，保留 `licenses/zashboard.LICENSE`。
- [OpenAI Codex CLI 0.177.4](https://github.com/openai/codex/releases/tag/rust-v0.177.4)：取 `codex-x86_64-unknown-linux-musl` 原文件，命名为 `codex`。Apache-2.0，保留 `licenses/codex.LICENSE` 和 `licenses/codex.NOTICE`。CLI 许可不授予模型服务使用权。

## 随包提供的官方原版归档

[Google Antigravity CLI 1.6.4](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.6.4) 使用**未改动的官方归档** `agy_cli_linux_x64.tar.gz`（133,361,554 字节），唯一成员为 `antigravity`（Linux x86-64 ELF，377,484,264 字节）。`--verify-agy` 按 `components.lock.json` 复核归档与成员摘要后原样复制，不另行输出可执行文件。用户确认选装后，Paseo 通过 `agy acp` 使用官方运行时。

[发行标签 README](https://github.com/google-antigravity/antigravity-cli/blob/1.6.4/README.md) 指向 [Antigravity 附加条款](https://antigravity.google/terms)。条款允许第三方界面通过 ACP 等受支持接口运行未修改的官方程序，不允许在外部直接使用其凭据或绕过运行时。`archive_only` 不代表获得再分发许可；[Google 通用条款](https://policies.google.com/terms) 对复制、修改和分发设有限制。内部使用和向外部提供归档是否获准取决于适用协议，须分别确认。

只有整个内置附件目录不存在的旧镜像才会提示另选 AGY 来源（自备官方归档或显式联网下载）。目录存在但单件缺损时停止，不能靠另放 Windows 附件绕过校验。

## 中文输入法联网制品

输入法由副本内的 `assets/setup/input_method.py` 按用户选择联网安装，不进入离线附件。Debian 的 Fcitx5、Rime、拼音数据、字体和插件由 Debian APT 管理，许可见各包的 `/usr/share/doc/<包名>/copyright`；Ubuntu 候选仅完成相关依赖求解，尚未实测。按目标选择应用的示例及 GUI 限制见[中文输入法](docs/INSTANCE.md#中文输入法仅联网选装)。万象使用 [CNB 上游仓库](https://cnb.cool/amzxyz/rime-wanxiang) 发布的标准版和模型，按上游许可使用，不在镜像中预置或转发。

| 资源 | 下载内容 SHA-256 |
| --- | --- |
| [标准版 v18.4.1](https://cnb.cool/amzxyz/rime-wanxiang/-/releases/download/v18.4.1/rime-wanxiang-base.zip) | `7af62c7e50ca7f426c1d2b831831a35d465d7899d3f297d60426f904e908c702` |
| [语法模型 model](https://cnb.cool/amzxyz/rime-wanxiang/-/releases/download/model/wanxiang-lts-zh-hans.gram) | `9dee9f9135e46dd953cfd4d233d566d839f2447738503d6047211b2313ef8bf6` |

`model` 标签可能更新。若摘要变化或上游移除旧标签，需重新核对来源、内容与兼容性，更新安装器和本表并重新封包，不自动降级或改用其他来源。
