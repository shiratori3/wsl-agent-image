# 从源码构建 WSL Agent Image

[项目首页](README.md) · [整体架构](ARCHITECTURE.md) · [最终交付验收](docs/maintainers/TESTING.md#验收最终交付包)

## 发行版参数与候选限制

源码根目录包含 `build.sh`、`assets/` 和 `lib/`，缓存默认位于本项目的 `.tmp/`。默认 `debian-13` 对应 `debian13-agent` / `Debian13-Agent`，`ubuntu-24.04` 对应 `ubuntu2404-agent` / `Ubuntu2404-Agent`。

```text
bash build.sh [--distro debian-13|ubuntu-24.04] [--profile core|agent|full] [--baseline DIR --baseline-sha256 HASH] --reproduce OUT
bash build.sh [--distro debian-13|ubuntu-24.04] [--profile core|agent|full] [--baseline DIR --baseline-sha256 HASH] --reproduce-full OUT [--windows-offline]
bash build.sh [--distro debian-13|ubuntu-24.04] --build-baseline OUT
bash build.sh [--distro debian-13|ubuntu-24.04] --verify-baseline DIR --baseline-sha256 HASH
```

`--distro` 如有指定，必须放在 `build.sh` 参数首位；省略时旧调用保持不变。`image.py pack` 和 `image.py verify` 在各自子命令之后接受 `--distro`。同一发行版决定派生文件名、向导、升级附件和文档。只有 `build.sh` 的两种复现模式和 `image.py pack` 会展开输出路径中的 `{product}`；其他示例直接指定实际路径。

`--profile` 必须放在 `--distro` 之后、`--baseline` 或操作之前；省略为 `full`，兼容旧调用。它也适用于 `--check-target [--full]`。`image.py pack`、`verify` 和 Ubuntu `reuse` 在子命令后接受 `--profile`，省略同样为 `full`。`--full` 在目标预检中表示检查完整 Windows 附件，**不是**应用档位。10 件与 17 件分别是基础包与 Windows 附件齐全的交付规格，与三种档位正交。内容和限制集中见[系统基线与应用配置](ARCHITECTURE.md#系统基线与应用配置的边界)。

以下示例从 Linux amd64 上的源码根目录运行。先看[构建机要求](#准备构建机)。两个产品都可按锁复现，使用独立缓存。Ubuntu 不开放滚动构建。Debian 系统锁已离线裁减 138 包，现有 256 行、124 件 deb，保留 `libatomic1` 并标为 manual；Ubuntu 原本无 Chromium，系统锁不变。旧构建记录不代表当前源码已完成真实构建和验收。

两产品三档按锁装配 Lightpanda 1.0.11（AGPL-3.0），但不将其放入公开瘦种子。[断网 Core 客体](docs/maintainers/TESTING.md#断网-core-浏览器功能验收)已验证版本、回环页与 Playwright CDP，真实 WSL 环境尚未实测。它不是图形浏览器，图形调试请使用 [Windows 宿主浏览器](docs/INSTANCE.md#浏览器调试)。

- `--reproduce OUT`：10 件基础包，含未初始化 RootFS、向导、两份清单、升级程序和四份说明，不收集 Windows 安装附件。清单登记附件不等于附件已随包提供。
- `--reproduce-full OUT`：在同一产品的基础包上加 7 件。两个 WSL MSI、Dashboard ZIP、Windows Terminal、Zed 安装包及 Linux 服务端这 **6 件**可按锁自动下载。**第七件**是已审的目标专属 Zed 便携 ZIP，不自动下载或制作。先放入对应 Windows 缓存；缺件时保留已验下载并停止。`--windows-offline` 只能跟在完整模式的输出目录后，要求 7 件齐全，仅让附件准备容器断网，不约束拉取 Docker 镜像、获取 Linux 输入或 npm 构建。

| 目标 | 普通用户的 Windows 缓存（相对源码根目录） | 已审第七件，保持原名和原字节 |
| --- | --- | --- |
| `debian-13` | `.tmp/debian13-agent-reproduce-windows/` | `Zed-1.29.3-Portable-x64.zip` |
| `ubuntu-24.04` | `.tmp/ubuntu2404-agent-reproduce-windows/` | `Zed-1.29.3-Portable-x64-ubuntu2404-agent.zip` |

root 入口的缓存后缀为 `-reproduce-root-windows/`。表中是校验所需的文件名，**本项目不提供预制 Zed 便携 ZIP**。完整构建前须确认重封装权限，按目标[自行制作](#自行制作同版-zed-便携包)并[核验或重绑摘要](#审核与绑定)。同一版本的两种 ZIP 不能改名互用。

Ubuntu Full 使用独立的 18 项官方模板基线，不含 Debian 旧历史；已核验的 Ubuntu 便携包仅限原有内部试装许可指定的本人使用，不得分发。自有源码的 [Apache-2.0 许可](LICENSE)不替代第三方软件或整包的分发许可。参阅[验证状态](README.md#发行版与当前状态)和[来源与许可范围](SOURCES.md)。

### 锁定系统基线

`--build-baseline` 按所选发行版构建未初始化的内部系统基线，输出目录须不存在；它不是可导入的 Core 成品。生成后记录输出的 `BASELINE_SHA256`，通过独立可信渠道保管与传递，而不是从同目录文件推导信任值。以下命令适用于可信的 Linux amd64 Docker 构建环境；输出放在[本轮工作目录](#临时输出与正式交付)。

```bash
BASELINE="${WORK:?}/debian13-system"
bash build.sh --distro debian-13 --build-baseline "$BASELINE"
# HASH 为独立可信渠道取得的 baseline.json 摘要，不是 system.tar.gz 摘要
bash build.sh --distro debian-13 --verify-baseline "$BASELINE" --baseline-sha256 "${HASH:?}"
OUT="${WORK:?}/debian13-core"
bash build.sh --distro debian-13 --profile core \
  --baseline "$BASELINE" --baseline-sha256 "${HASH:?}" --reproduce "$OUT"
python3 -IB image.py verify --distro debian-13 --profile core "$OUT/files/debian13-agent.tar.gz"
```

基线目录仅含 `baseline.json` 与 `system.tar.gz`。独立摘要锚定规范清单，清单锚定归档、发行版、架构、基础归档、装配镜像、Docker 公钥、系统锁及指定系统配方；消费时核验归档摘要、结构、账号、机器身份和系统包等。系统锁或绑定的配方变化会使旧基线不匹配，须在可信环境重新生成并独立核验；不要重算同目录摘要冒充授权。摘要一致不证明来源可信或取代实机验收。消费基线仍需按所选档位获取应用输入并执行装配和封包。

此机制与 Debian 的[滚动系统缓存](#复用系统层母版)独立，不混用；也不是 Ubuntu `reuse` 的最终 RootFS。锁定复现使用 Docker；另有受限的[无特权归档路径](#受限无特权归档路径)。

如需在 GitHub Actions 手动试构建、审批后将原始文件保存到私有 GHCR，或在 Colab 按独立摘要只取 Core，见[私有种子操作手册](docs/maintainers/SEEDS.md)。配置工作流不等于已授权上传、发布或使用云端运行时。

已登记的 Debian 13 公开瘦种子不是完整 Core，不含应用运行树或 Lightpanda，也不等于私有 Full。普通用户先按[补齐缓存并离线装配](docs/maintainers/PUBLIC-CORE.md#补齐缓存并离线装配)准备所选材料，再生成原有三档；不会恢复 Chromium、OpenH264 或其专属依赖。已登记记录摘要与未发布可信种子归档摘要不同，二者都不能套用下文完整 Core 的 `--seed-sha256`。[实测范围](docs/maintainers/PUBLIC-CORE.md#实测记录与已知限制)不等于三档均已实机验收。

`docker-locked` 路线以 `bash build.sh --distro debian-13 --profile core --reproduce OUT` 所生成的未初始化 Core 为输入，以独立可信的 Core 归档摘要投影；实际构建出处仍须维护者核对。其后端配方、锁、Core 归档、投影、OCI 和审核绑定独立于既有 mkosi v26 路线。未登记消费使用 `--public-seed-sha256`；它与已登记的 `--public-release-sha256`、完整 Core 的 `--seed-sha256` 严格互斥，不能代替发布或云端授权。命令和本地、Colab 示例见[未登记种子测试](docs/maintainers/PUBLIC-CORE-MAINTAINER.md#未登记种子的本地或-colab-消费)；文档不代表真实构建或实机验收。

### 受限无特权归档路径

`image.py archive` 面向普通 Linux 账号，支持 Debian 13、Ubuntu 24.04 的 `core`、`agent` 和 `full`；`--distro` 和 `--profile` 均须显式指定。使用隔离模式 `python3 -IB`，需要本地 Git 和 GNU 工具。按[临时输出与正式交付](#临时输出与正式交付)准备可信、私有且已存在的输出父目录 `$WORK`，须归本人所有、组和其他人不可写，不要放在缓存或原交付目录内。输出子目录须不存在。例如：

```bash
python3 -IB image.py archive --distro debian-13 --profile core \
  --seed /path/to/files/debian13-agent.tar.gz --seed-sha256 "$HASH" \
  --cache "$PWD/.tmp/debian13-agent-reproduce" --output "$WORK/core-offline"
python3 -IB image.py verify --distro debian-13 --profile core \
  "$WORK/core-offline/files/debian13-agent.tar.gz"
```

`HASH` 须由独立可信渠道提供，绑定可信、已构建且未初始化的同产品 Core 归档；文件须保持产品原名，为独立普通文件，且可由当前源码验收。不要用同目录的校验文件代替独立信任。不能使用已登录副本、系统基线或从实例抽取的系统母版。锁定系统基线位于创建账号之前，本路径不模拟 `useradd`、PAM、WSL 和系统单元配置。

此路径只读缓存中的 `apps/`、`components/` 和 Full 所需的 `skills/`，不回落到网络；按锁在本地重建所选应用、许可证和受管模板，包括 Agent 的选装材料，保留种子中的系统、账号和 WSL 状态，不安装新系统。输出同名归档的 10 件基础包。Full 不使用旧 Full 归档作输入，也不信任未锁定的上游运行产物；默认 Docker 构建路径不变。

#### Full 共享运行层

使用 Debian 13 公开瘦种子时，先按[分档预取与离线装配](docs/maintainers/PUBLIC-CORE.md#补齐缓存并离线装配)用 `scripts/prefetch_public.py` 准备原件。`--check-only` 只读核对该档缓存，不生成运行层。下文示例使用的则是未初始化的完整 Core 归档，两种种子不能混用信任参数。

已登记的旧瘦种子按历史配方独立复算，不改写旧登记。当前源码的 Full 插件已更新，须按当前锁生成运行层并独立保存新摘要，不能拿旧运行层摘要验证新运行层；历史装配结果不代表新版已实测。

Full 另需从本地锁定输入生成并校验共享运行层；`core`、`agent` 不接受运行层参数。生成需普通账号、Linux x86_64、`libseccomp.so.2`、Debian 系动态加载器及库路径，默认强制 Landlock ABI ≥ 6，失败即停止，不自动回退。仅在 Colab 等无敏感数据的临时隔离环境，可明确选择[跳过 Landlock 的例外](docs/maintainers/PUBLIC-CORE.md#full-从空缓存生成)：失去文件系统及跨域信号隔离，仍强制 seccomp。运行层固定为 Linux x86-64 glibc，绑定 Node 22.23.1（模块 ABI 127）和 24.22.2（模块 ABI 137），两者均支持 N-API 10。运行层仅存放 Paseo、DSH 的 npm 运行树及 Better Paseo 两份归档和 `runtime.json`。双 Node、Magpie、模型、技能等仍从本地锁定缓存重建，不从旧 Full 提取。

生成器按锁定的 registry 地址和 SHA-512 选取 npm 内容，不信任缓存索引。仅执行已校验 Node 自带的离线 `npm ci`，禁用生命周期脚本和自动命令链接，退出后按锁生成 `.bin`；不执行依赖的安装脚本、不回退到本机编译。装配时单独核对 Paseo 的 esbuild 入口与 Linux 二进制摘要，按已审规则写入同源硬链接。

Better Paseo 的固定构建命令在插件暂存目录中运行，默认由 Landlock 限制写入范围和可执行程序。显式传入 `--allow-no-landlock` 时，暂存目录不再是强制边界，构建进程可读写当前账号有权访问的其他文件、执行其他程序。两种模式都核对源码、构建声明、esbuild 和运行树。若依赖需要新的安装步骤、原生件或网络，停止并单独审核，不用其他平台或其他版本的产物代替。

```bash
python3 -IB image.py build-runtime \
  --cache "$PWD/.tmp/debian13-agent-reproduce" --output "$WORK/runtime"
# 将输出的 RUNTIME_SHA256 通过独立可信渠道保管和传递给 RUNTIME_HASH
python3 -IB image.py verify-runtime \
  --runtime "$WORK/runtime" --runtime-sha256 "$RUNTIME_HASH"
python3 -IB image.py archive --distro debian-13 --profile full \
  --seed /path/to/files/debian13-agent.tar.gz --seed-sha256 "$HASH" \
  --cache "$PWD/.tmp/debian13-agent-reproduce" \
  --runtime "$WORK/runtime" --runtime-sha256 "$RUNTIME_HASH" --output "$WORK/full-offline"
python3 -IB image.py verify --distro debian-13 --profile full \
  "$WORK/full-offline/files/debian13-agent.tar.gz"
```

`RUNTIME_SHA256` 是运行层**清单**摘要，不是归档或最终交付包摘要。应在可信源码与输入上审核生成日志并独立保存此值；可从另一份锁定缓存重新生成并比较。不得直接信任同目录清单或由它自行建立信任。消费时在私有副本上复核摘要、生成配方、锁、平台、原生件和树内容。旧配方须在新目录独立重新生成，不能重签旧目录。静态 ABI 核验不是实际加载原生模块或启动服务。

种子只复制到私有暂存区，先校验摘要、Core 状态与完整 dpkg 锁，再按授权路径替换；不展开系统树。保留项按 tar 原始字节透传，包括属主、权限、链接、扩展属性和 ACL。跨替换边界的硬链接、待替换项携带的未知扩展属性或不支持的归档格式会阻止发布。写完回读成员内容和元数据，连同交付清单、目标档位和系统锁一并检查后才发布。日志中的新增成员摘要不是最终压缩包摘要。

归档路径和上述 `verify` 是静态验收，不执行 chroot 内的 `just` 动态导航或 WSL 操作，不能代替完整构建流程和实机验收。后续导入、改密、服务恢复或升级实测需要另行授权。

### 临时输出与正式交付

以下写入示例在**源码根目录**的同一 Bash 会话中运行。每个事项先创建一次独立工作目录，记下打印的路径；只读检查无需创建。新输出的父目录须已存在且可写，不要预建工具要生成的目录。

```bash
WORK=$(test -f build.sh && mkdir -p -- .tmp && mktemp -d -- "$PWD/.tmp/agent-image.XXXXXXXX")
printf '本轮工作目录：%s\n' "${WORK:?工作目录创建失败，请停止}"
```

临时构建、封包、候选和手动保存的测试输出分别放在 `$WORK` 的子目录中。各示例会重新设置 `OUT`，复核前确认它指向本次要检查的副本。换终端时先核对归属，再将 `WORK` 设回该绝对路径。

测试脚本自行管理的临时目录沿用原机制，`WORK` 不会重定向它们。可复用的[下载和构建缓存](#版本缓存和重试)留在原位置，不放进本轮目录。收尾时仅清理本轮不再需要的临时文件，保留必要证据。这是操作约定，不改变工具对显式路径的支持。

#### Windows 测试隔离

Windows 测试须另获授权，在获准的 Windows 临时根下创建本轮唯一、归属明确的普通子目录，不使用 Linux 的 `$WORK`。不要假定安全软件已经放行。复制或运行 PE 前，确认父子进程的 `TEMP`、`TMP` 与 `.NET` 临时路径都指向本轮目录，编译器输出和临时 DLL 也放在那里。

发现拦截、异常消失、拒绝访问或挂起时停止同类操作，保留每次尝试的原始输出、错误、退出码、路径、哈希和进程证据。不得关闭防护、绕过拦截、修改白名单或擅自上传样本。只清理本轮归属明确且不再需要的临时文件，复核剩余进程与产物。

正式交付须另获授权，在批准的交付根下按产品、日期与源码版本新建目录，保留旧包，按[最终交付验收](docs/maintainers/TESTING.md#验收最终交付包)复核。测试目录不能作为交付位置。

### Ubuntu 基础包

先检查目标。构建时使用[独立工作目录](#临时输出与正式交付)；最后一行可在构建容器外单独复验：

```bash
bash build.sh --distro ubuntu-24.04 --check-target
OUT="${WORK:?}/ubuntu2404-agent"
bash build.sh --distro ubuntu-24.04 --reproduce "$OUT"
python3 -IB image.py verify --distro ubuntu-24.04 "$OUT/files/ubuntu2404-agent.tar.gz"
```

`--reproduce` 会按锁获取输入，不需要提前填满缓存，也不会生成签名索引等审计材料。仅在另存了完整 `metadata/` 等材料时才使用 [`--verify-cache`](#核验-noble-系统缓存)。缓存核对不能代替构建或[实机验收](docs/maintainers/TESTING.md#验收最终交付包)。

### Ubuntu 本地瘦种子

Ubuntu 不提供公开种子或匿名拉取，原因见[许可与源码审计](SOURCES.md#ubuntu-本地使用与源码审计)。从官方归档构建锁定 Core 需要 Docker；持有自建种子及独立可信摘要后，可用本地缓存无 Docker 装配三档。

从自有、未初始化的 Core 开始。`CORE_SHA` 须独立绑定下列构建生成的归档，不能用随包校验表代替。按[临时输出与正式交付](#临时输出与正式交付)准备 `$WORK`：

```bash
bash build.sh --distro ubuntu-24.04 --profile core --reproduce "$WORK/locked-core"
python3 -IBS lib/noble_public_projection.py project \
  --core "$WORK/locked-core/files/ubuntu2404-agent.tar.gz" \
  --core-sha256 "$CORE_SHA" --output "$WORK/projected"
```

独立保存投影输出的种子 SHA-256，后续用它设置 `SEED_SHA`。以下以 Agent 为例，使用普通账号，将 `CACHE` 指向 Ubuntu 专用的私有缓存。`--check-only` 只读核验；如有缺件，可在联网环境去掉该参数预取原件，再离线复核。

```bash
python3 -IBS scripts/prefetch_public.py --distro ubuntu-24.04 --profile agent \
  --cache "$CACHE" --check-only
python3 -IB image.py archive --distro ubuntu-24.04 --profile agent \
  --seed "$WORK/projected/ubuntu2404-public-seed.tar.gz" \
  --public-seed-sha256 "$SEED_SHA" --cache "$CACHE" --output "$WORK/agent"
python3 -IB image.py verify --distro ubuntu-24.04 --profile agent \
  "$WORK/agent/files/ubuntu2404-agent.tar.gz"
```

换档时同步修改三处 `--profile` 和输出路径。仅 Full 装配需另传 `--runtime` 和 `--runtime-sha256`，可直接复用符合当前锁的[双发行版共享运行层](#full-共享运行层)。`--public-seed-sha256` 校验本地归档，不表示已公开登记。见[离线实测范围](docs/maintainers/TESTING.md#ubuntu-本地装配实测)。

### Ubuntu 完整试装包与复用

**从源码完整复现**：上表 Ubuntu ZIP 的独立复审 SHA-256 为 `91701640e6603428af992931a34707c341e7e49c3c7ce069c3915e51871db795`。备好附件和[本轮工作目录](#临时输出与正式交付)后选一条构建命令，再运行两项验收：

```bash
OUT="${WORK:?}/ubuntu2404-agent-full"
bash build.sh --distro ubuntu-24.04 --reproduce-full "$OUT"
# 附件均已缓存时，用下一行替换上面的构建命令：
# bash build.sh --distro ubuntu-24.04 --reproduce-full "$OUT" --windows-offline
python3 -IB image.py verify --distro ubuntu-24.04 "$OUT/files/ubuntu2404-agent.tar.gz"
python3 -IB lib/windows_assets.py verify --distro ubuntu-24.04 "$OUT"
```

输出目录须不存在。完整附件校验不代替 `image.py verify` 的 RootFS 内部检查。交付的统一 `files/packages.json` 由 Debian 原 [files/packages.json](files/packages.json) 与独立已审 [files/zed.ubuntu-24.04.json](files/zed.ubuntu-24.04.json) 增量生成；在线 `update_packages.py` 换包仍仅限 Debian。

**只重新装配，不重建 Linux**：`image.py reuse` 仅支持 Ubuntu。将 `ARCHIVE` 设为已验、未初始化的普通归档路径（原名 `ubuntu2404-agent.tar.gz`），`ROOTFS_SHA256` 设为独立保管的 64 位小写十六进制摘要，`CACHE` 指向已备齐 7 件原件的目录。以下输出目录均须不存在，父目录须存在。已有仅含对应 7 件的平铺目录时，可省略 `prepare` 并把 `--source` 改为该目录。

```bash
SEVEN="${WORK:?}/ubuntu2404-seven"
OUT="${WORK:?}/ubuntu2404-staging"
python3 -IB lib/windows_assets.py prepare --distro ubuntu-24.04 \
  --offline --cache "${CACHE:?}" --output "$SEVEN"
python3 -IB image.py reuse --distro ubuntu-24.04 \
  --archive "${ARCHIVE:?}" --sha256 "${ROOTFS_SHA256:?}" --output "$OUT"
python3 -IB lib/windows_assets.py attach --distro ubuntu-24.04 \
  --source "$SEVEN" --delivery "$OUT"
python3 -IB image.py verify --distro ubuntu-24.04 "$OUT/files/ubuntu2404-agent.tar.gz"
python3 -IB lib/windows_assets.py verify --distro ubuntu-24.04 "$OUT"
```

`reuse` 先复制归档，核对摘要和归档内部状态，再用当前源码生成新的 10 件基础包。它不读取旧向导和旧清单，不替换归档内的程序，也不能从归档本身或同目录摘要证明来源。不要使用已登录实例的导出物。`attach` 只用于新副本；不要向旧目录追加 ZIP。若项目内模板或锁与原包不符，按原版源码核查差异，不放宽校验。

Ubuntu 增量锁在 `lib/windows_assets.py` 中按原始字节固定。`sourceZedSha256` 核对共享的 `zed` 对象（仅去掉 `portable.sha256`，按键排序，以无空白的 JSON 计算 SHA-256），使程序、服务端或许可变更必须重新审核。两个目标只替换 README、启动器及整包名称和摘要，初始设置另按源码复核。不得从缓存、候选的 `.review.sha256` 或交付副本自动回填信任值。

### 核验 Noble 系统缓存

在源码根目录使用 Python 3.11+、`gpgv` 和已保留的完整缓存。以下命令断网可用，不需要 root、Docker 或宿主 APT 配置，不会下载、安装或生成产品：

```bash
bash build.sh --distro ubuntu-24.04 \
  --verify-cache .tmp/ubuntu2404-agent-reproduce
```

- 基础归档为 [Canonical 24.04.5](https://releases.ubuntu.com/24.04.5/) 的 `ubuntu-24.04.5-wsl-amd64.wsl`，SHA-256 `bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e`。`metadata/` 保存同批 `SHA256SUMS`、`SHA256SUMS.gpg` 和 [Ubuntu 公钥环](https://archive.ubuntu.com/ubuntu/project/ubuntu-archive-keyring.gpg) `archive.gpg`。镜像签名指纹为 `843938DF228D22F7B3742BC0D94AA3F0EFE21092`，APT 签名指纹为 `F6ECB3762474EDA9D21B7022871920D1991BC93C`。
- 使用 `archive.ubuntu.com/ubuntu` 的 `noble`、`snapshot.ubuntu.com/ubuntu/20261224T000000Z` 的 `noble-updates` 和 `noble-security`，均为 main、universe、amd64。另用 `download.docker.com/linux/ubuntu` 的 noble stable amd64，[Docker 公钥](https://download.docker.com/linux/ubuntu/gpg)主指纹为 `9DC858229FC7DD38854AE2D88D81803C0EBFCD88`。`system/docker.asc` 为原件，`metadata/docker.gpg` 为去掉 ASCII 装甲后的公钥。
- `metadata/lists/` 保存四份 `InRelease` 和七份压缩 `Packages`，文件名取 HTTPS 地址去掉协议并把 `/` 换成 `_`。[`noble_cache.py`](lib/noble_cache.py) 固定本批元数据摘要，验证签名及索引内的 SHA-256，并逐一匹配锁中的来源、版本、架构、包名、摘要和 `system/<SHA256>.deb`。Docker 仓库与发布清单会滚动；保留已核验的整套缓存，不能以同名新索引冒充旧证据。
- 解锁更新时，先独立审核新签名和摘要。在隔离的 APT 状态目录中使用基础归档的 `var/lib/dpkg/status`、`var/lib/apt/extended_states` 和上述索引。以 `apt-get -s --no-install-recommends --no-remove --with-new-pkgs upgrade` 求得升级项，再与 `lib/base.sh` 的 Ubuntu 系统包、Docker 包合并做 `install` 模拟。保留基础包原有自动标记，显式要求的包设为手动，新依赖设为自动。按包名排序写出六列：包名、版本、架构、标记、SHA-256、URL；基础归档未变的包末两列为 `- -`。锁和摘要必须一起复审，不能以本地缓存反推信任值。
- 2026-12-26 批次从 523 项起步，保留 340 项、升级 183 项、新装 31 项，不删除包。其中 `libatomic1` 是独立版 pnpm 的运行依赖。本次只裁减 Debian，Ubuntu 锁仍为 554 行，`lib/system.ubuntu-24.04.lock` 的 SHA-256 为 `76badb27715edf144f34b2545f0902c12dfcd46703f6576a7205c29b39fd8540`；日后调整 Ubuntu 锁须重新审核。`--verify-cache` 不重跑 APT，也不证明可运行；内部 `audit-noble` 用无网络的私有命名空间装配并逐项核对 dpkg 与 APT 标记，不提供产品输出。
- 同一缓存还须包含 `tools/` 下按原名保存的两份 [Ubuntu 工具归档](COMPONENTS.md#ubuntu-独立工具)。`--verify-cache` 同时核对归档、程序及许可。旧缓存只需补齐这两份已锁定的归档，不能用系统上的同名程序替代。

`audit-noble` 不是独立的断网入口。验证时由外层 Docker 使用 `--pull=never --network none --memory 3200m --memory-swap 3520m --cpus 1.5 --pids-limit 240`，沿用锁定装配镜像及项目命名空间参数。只读挂载已核验的基础归档、输入和必要源码，临时根目录位于一次性容器内。不要把该阶段单独放到可联网的宿主上运行。

### Ubuntu 历史验证记录

2026-12-26 的审计从 Canonical 24.04.5 WSL amd64 归档开始。在上述容器内按锁安装后核对了 554 项 dpkg 记录、498 项自动和 56 项手动标记，`dpkg --audit` 无输出。以 UID/GID 1000 加载了 Python bcrypt、Node 22 的 `node-pty`，调用了 esbuild 转换；Node 22.23.1、24.22.2、pnpm 11.15.1、Bun、uv、RTK、mise 的版本命令成功。mise 的联网版本检查因断网未完成。Magpie 和 OpenCode 只查动态链接，不代表进程和服务可用。另用锁定的 Git 2.43 验证了本地历史与禁止隐式抓取。

补入静态工具后重新从干净归档装配，`team.py` 完成安装。复核了 94 项受管文件的内容、权限和属主，以及两份程序与许可。以 `agent` 实测 `just 1.60.0`、全局命令列表、分层帮助及 `Dust 1.2.8` 对测试目录的统计。审计根目录未写产品标记，不可用作交付包。

同日另用 `--reproduce` 正式构建基础包。复用已核验缓存，外层为本次所有容器额外指定 `--pull=never --network none` 和资源上限。`locked` 装配及封包成功；容器内和宿主最终目录的 `image.py verify` 均通过。另从成品归档复核了 554 项软件包及自动标记、Ubuntu 标记、WSLg 入口和工具摘要，无 Chromium 包、无 Chrome DevTools MCP 注册。

**旧版 16 件试装包。** 仅旧版 `5b1a47f` 的 Ubuntu 清单将 `zed.portable` 设为 `null`，旧包按当时源码验收。后续个人内部试装用 `prepare --offline`、`reuse`、`attach` 复用同一已验归档，装配旧布局的 16 件副本，交付目录生成前后的逐件摘要及两项 `verify` 均通过。这次复用没有重建 RootFS，不能证明当前 17 件布局或从零运行 `--reproduce-full` 已通过，也没有验证 Windows 安装、WSL 导入或浏览器调试。

Ubuntu 和 Docker 软件包各自的版权声明、许可及对应源码义务须按实际包核对，见系统内 `/usr/share/doc/<包名>/copyright` 和 [Canonical 政策](https://ubuntu.com/legal/intellectual-property-policy)。官方签名不等于允许分发修改后的镜像。

### Mint Chromium 隔离评估（未采用）

2026-12-26 在独立容器中评估 Linux Mint 22 Wilma 的 `upstream` 组件。本节是历史证据，不是安装步骤或产品锁；没有把 Mint 密钥、软件源或包加入 Ubuntu 产品。当前决定是两产品移除 Chromium，而非暂缓采用此方案。

- [Mint 官方配置](https://github.com/linuxmint/mintsources/blob/master/usr/share/mintsources/wilma/mintsources.conf) 指定基础为 Noble、仓库为 `http://packages.linuxmint.com`，签名主指纹 `302F0738F465C1535761F965A6616109451BBBF2`。本次站点 HTTPS 握手失败；使用官方配置的 HTTP 地址，信任依据是独立指纹和签名，不是传输。经 Ubuntu 公钥服务器获取的密钥和已校验的 `linuxmint-keyring` 所带密钥都验过 `Release.gpg`。签名的 `Release` 日期为 2026-12-22，未声明 `Valid-Until`。其 SHA-256 为 `869fb94b78e7318fc04aad9932590f76301ddfe7f7afc3fac8fd6eb7d1198a3c`。
- `Release` → `upstream/binary-amd64/Packages.xz` → `chromium` 的摘要链通过。包版本 `159.0.8154.112~linuxmint1+mint22.3`，SHA-256 `afa9121deebfb79dab4260732b5c2860e054ab71de1af9c283bb7ca0a8f9c2c7`。上游版本号与当时 [Linux 稳定版](https://chromiumdash.appspot.com/fetch_releases?channel=Stable&platform=Linux&num=10) 一致，不等于已逐项确认补丁。包内 `copyright` 的上游名称和来源指向 `mintsystem`，尚不足以核实浏览器及第三方组件的分发义务。
- 复现 554 项 Ubuntu 系统锁后，仅装该浏览器及 Noble 的 `libnspr4`、`libnss3`、`libsecret-common`、`libsecret-1-0`、`libxss1`，不升级或删除原包。浏览器和 chromedriver 均缺少 `libasound.so.2`；另加 `libasound2t64` 和 `libasound2-data` 后浏览器版本命令成功。它与独立 `chromium-sandbox` 包冲突，安装脚本将自带 `/usr/lib/chromium/chrome-sandbox` 设为 `root:root 4555`。
- 运行容器使用 `--network none`、默认权限和 seccomp，未沿用系统装配阶段的额外能力。UID/GID 1000、有效能力为零，正常开启沙箱访问本地测试页时，创建命名空间被拒绝（`EPERM`），zygote 退出 82，浏览器退出 134。未禁用沙箱或放宽容器限制；不能据此判断真实 WSL 上的行为。
- [Mint 的更新渠道](https://blog.linuxmint.com/?p=3978)是其官方仓库，未找到 Chromium 专属的补丁时限承诺。Ubuntu 自身的软件源不能更新这个 Mint 包。若将来获准继续评估，先明确谁对照[上游安全公告](https://chromereleases.googleblog.com/search/label/Stable%20updates)跟进版本、检查签名元数据新鲜度并向已部署实例交付安全更新，再复核许可、依赖和目标环境的沙箱。不能以冻结一个版本替代安全维护。

### 离线核对候选输入

```bash
bash build.sh --check-target --full
bash build.sh --distro ubuntu-24.04 --check-target --full
# 可选：仅在已有本地基础归档和独立可信摘要时运行
bash build.sh --distro ubuntu-24.04 --inspect-base --base "${BASE:?}" --base-sha256 "${SHA256:?}"
```

前两条检查各自的完整 Windows 附件清单和源码绑定，均要求两个 WSL MSI 和唯一默认项，Ubuntu 另查该产品的便携版锁。不下载文件、不提权、不创建缓存，不代表实际附件已备齐。省略 `--full` 只查基础目标。第三条仅在已有本地 tar 或 gzip 归档且从可信渠道独立获得摘要时使用。它顺序读取而不解包，检查两处发行信息、amd64 的 dpkg、密钥环路径、产品标记、预置用户与 UID/GID 1000 冲突，并拒绝含 Chromium、其沙箱、Snap 过渡包或 `libopenh264-8` 的基础归档。它不能证明上游签名、密钥内容、所有归档成员的安全性或软件包可安装。预置账户冲突要另选或审阅基础归档，不自动删除账户。

`image.py pack --distro ubuntu-24.04` 从未初始化的 RootFS **目录**封包，锁定复现的装配阶段也使用这个入口。已有可信**归档**则用 `reuse`。单独封包和 `verify` 通过不证明执行过锁定复现或获准发布。目标专属的升级附件摘要须独立审核：Debian 的值在 `Prepare-WSL.ps1`，Ubuntu 的值在 `image.py` 的 `delivery_files()`，不可从待交付附件自动回填。

### Debian 13 复现

**只构建镜像和向导用 `--reproduce`，交付全套离线附件用 `--reproduce-full`。** 两者都自动准备 Linux 输入、组装 Debian、压缩并检查归档。无需 Git 历史、个人配置、预先安装 `just`、旧交付目录或已导入的 WSL。基础包无需 Zed 便携 ZIP；完整模式的额外输入为本项目 Zed 便携 ZIP，没有官方下载地址，须由有权使用的人提供或[自行制作并核验](#自行制作同版-zed-便携包)。

另外两种情况不用照此流程操作：

- 已有一套核验过的应用制品，要用当前 APT 源重建系统或刷新系统缓存：走[维护者自备输入流程](#构建和封包)。这条路径不保证与发行版的系统包版本一致。
- 只改 Windows 向导、MSI、Dashboard 或说明：沿用可信的原 RootFS，参照[更换安装包](docs/maintainers/WINDOWS-WIZARD.md#维护者更换安装包)或[文档维护](CONTRIBUTING.md#文档维护)。

## 准备构建机

以下命令都在 **Linux amd64 的源码根目录**运行，不是在 Windows PowerShell 或源码子目录中运行。

1. 取得完整源码，包括锁文件、应用模板和 `assets/` 内的 [WSLg、Fcitx5 文件](SOURCES.md)。复制时排除 `.tmp/`、交付目录和个人配置。
2. 准备 Bash、GNU coreutils、`flock` 和可用的本地 Docker。当前账号需能使用 Docker，源码根目录的 `.tmp/` 和输出父目录须可写。容器直接挂载本机源码和工作目录，不要指向远程 Docker 主机。
3. 预留下载缓存、Docker 镜像、展开后的文件系统和压缩归档所需的空间。按目标准备 Debian 官方 WSL 归档和 Debian Snapshot，或 Canonical WSL 归档和 Ubuntu 软件源。冷构建还需要访问 Docker Hub、`mirror.gcr.io`、Docker CE、GitHub、npm、Node.js 和 Hugging Face。
4. **运行前核对代理环境。** [复现入口](lib/reproduce.sh)向联网容器传入已定义的 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 及小写变量。[应用构建](lib/app_inputs.py)中的部分 `npm ci` 会执行依赖安装脚本，这些脚本也能读取传入的值。使用适合构建任务的代理配置，避免暴露个人代理口令和内网绕过列表；不要把变量原值贴到日志或问题报告中。

先做只读检查。Docker 的服务端应是本机 Linux amd64；`build.sh --help` 只显示参数，不开始构建。

```bash
uname -sm
command -v bash flock docker
docker context show
docker info --format '{{.OSType}} {{.Architecture}}'
df -h .
bash build.sh --help
```

## 执行构建

以下以默认 Debian 为例，Ubuntu 对应命令见[完整试装包与复用](#ubuntu-完整试装包与复用)。先准备[本轮工作目录](#临时输出与正式交付)，按需选择一种模式。只需 Linux 镜像、向导和说明（10 个文件）：

```bash
OUT="${WORK:?}/debian13-agent"
bash build.sh --reproduce "$OUT"
```

完整交付（17 个文件）：普通用户先把清单指定的 `Zed-1.29.3-Portable-x64.zip` 放入源码根目录的 `.tmp/debian13-agent-reproduce-windows/`，不要直接解压。然后一条命令获取其余 6 件、构建并封包：

```bash
OUT="${WORK:?}/debian13-agent-full"
bash build.sh --reproduce-full "$OUT"
```

若 7 件均已备齐，可在上述命令末尾加 `--windows-offline`。这只禁止附件准备容器联网，不保证 Docker 拉取、Linux 输入或 npm 安装脚本断网可用。完整模式不会安装、执行或自动拆解任何 Windows 程序。

从空缓存运行完整模式，会依次下载并校验 6 件官方附件，然后因缺少本项目便携 ZIP 停止，不生成输出目录，也不开始 Linux 应用构建。可在缓存中取得已核验的官方安装包。补齐已绑定的便携 ZIP 后重跑原命令即可。断网缺件、同名缓存损坏、非普通文件或摘要不符时停止，不覆盖原件；核对后由维护者单独处理问题文件，不清空共享缓存。只复用已验收的文件，不续用未完成的下载。

容器以 `/repo` 为工作目录。[复现入口](lib/reproduce.sh)只读挂载指定源码，不挂载整个项目根。Linux 输入、Windows 附件准备、断网插件编译与封包分别逐项挂载 16、13、3 个文件。断网预检和装配使用 12 项，其中包括 `assets/`、`docs/`、`files/`、`lib/` 四个目录。保留原目录结构和普通文件，不用链接替代挂载源，不在这些位置放个人文件或临时输入。`.tmp/` 不随源码挂入，按阶段分别提供工作区、下载缓存、Windows 附件和输出目录。

观察最外层的三个阶段和最后的 `RESULT`，不要把某个子命令的 `OK` 当作整个构建成功。

| 阶段 | 实际操作 | 失败时优先检查 |
| --- | --- | --- |
| `1/3` 断网预检 | 检查 WSLg 脚本、五份输入法模板、独立挂载、`/proc` 和创建设备节点的能力。 | 是否取得完整源码；Docker 是否允许命名空间、挂载和 `mknod`。 |
| `2/3` 获取与构建 | 普通用户下载并核验基础归档、系统包、组件和技能，用两套锁定的 Node SDK 安装应用依赖。Better Paseo 单独按锁安装生产依赖并禁用生命周期脚本，另在仅可写插件暂存目录的断网容器中编译。容器退出后由独立断网步骤验树、打包、生成清单。 | 具体失败的上游、代理环境、版本与 SHA-256。摘要不符时先核对来源，不改锁来消除报错。详见 [Better Paseo](assets/apps/README.md#better-paseo)。 |
| `3/3` 断网装配与验收 | 用准备好的本地包安装系统，核对已安装包集合，装配应用和模板，再执行 `image.py pack` 和 `verify`。 | 第一条包版本差异、模板或权限错误、磁盘空间。通过后才发布到指定目录。 |

只在可信的构建机和源码上运行。预检与装配容器使用按摘要固定的精简镜像、`--network none`、`SYS_ADMIN`、`MKNOD` 和 `seccomp=unconfined`；脚本不修改宿主 AppArmor 策略。联网阶段使用[按摘要固定](lib/reproduce.sh)的 `python:3.13.18-trixie`，移除额外能力并禁止获得新权限。断网指容器内的阶段，不表示首次拉取容器镜像可以离线完成。

## 构建和封包

这是仅适用于 Debian 的高级维护流程：自备完整输入，使用构建时的滚动 APT 源，而非锁定系统包。Ubuntu 或需要复现锁定版本时使用[复现入口](#执行构建)。手工构建需要有 chroot 和挂载能力的 Linux、管理员权限及足够磁盘空间；首次构建或刷新系统层需要访问软件源。使用不挂载个人目录或宿主盘的一次性环境：chroot 和命名空间隔离构建路径、挂载与进程，并非执行不可信安装脚本的沙箱。

默认基础归档是 `.tmp/debian13-agent-base/Debian_WSL_AMD64_v1.26.0.0.wsl`，对应 [Debian 官方 WSL 归档](https://salsa.debian.org/debian/WSL/-/jobs/9606244/artifacts/raw/Debian_WSL_AMD64_v1.26.0.0.wsl)（Debian 13.5 amd64）。每次解包前校验源码固定的 SHA-256；缺失或不符即停止，不自动下载、覆盖或换版。优先从可信制品准备该归档；容器构建时单独只读挂载。使用其他本地归档须同时指定 `--base PATH --base-sha256 SHA256`，不改变默认缓存。可参考 [Microsoft WSL 发行版清单](https://github.com/microsoft/WSL/blob/master/distributions/DistributionInfo.json) 的 `ModernDistributions.Debian` 核对来源与摘要，确认版本为 Debian 13 amd64。不要用已登录实例的导出物。

`--inputs` 须指向已备齐的完整本地输入：[`provision.py` 的 `FILES`](assets/apps/provision.py) 所列 18 件应用制品及普通文件 `SHA256SUMS`，并按[组件说明](COMPONENTS.md)准备 `--verify-agy` 的完整 `out/`（含许可）置于 `components/`。技能包另按锁准备，不加入应用的 `SHA256SUMS`。应用输入和许可详见[应用说明](assets/apps/README.md)。没有独立的一键应用输入准备入口；自动准备由复现流程内部完成，因此此路径适合已有可信完整制品的维护者，不能只运行 `prepare_skills.py` 就视为输入已备齐。清单只能检错，固定上游制品另与源码摘要比对，来源和许可仍需独立核实。

在源码根目录先创建[独立工作目录](#临时输出与正式交付)，把 `INPUTS` 设为上述输入目录的绝对路径。以下命令均从源码根目录运行，`sudo` 须保留当前工作目录。构建和封包需要 root；封包输出默认归 root 所有，若当前用户没有读取权限，请由构建管理员复核。两个输出目录必须不同且均不存在，父目录须已存在。

```bash
# 仅在输入目录尚未准备技能包时，先以普通用户执行下一行
# python3 -IB prepare_skills.py "${INPUTS:?请指定制品目录}"
sudo bash build.sh \
  --system-cache "$PWD/.tmp/debian13-agent-system" \
  --inputs "${INPUTS:?请指定完整制品目录}" --rootfs "${WORK:?}/rootfs"
sudo python3 -IB image.py pack \
  --rootfs "$WORK/rootfs" --output "$WORK/debian13-agent" --version 1.1
python3 -IB image.py verify "$WORK/debian13-agent/files/debian13-agent.tar.gz"
```

省略 `--system-cache` 即单次完整构建。默认 Docker CE 来源为阿里云；需要官方仓库时显式传入 `sudo DEBIAN13_AGENT_DOCKER_SOURCE=official bash ...`。两者使用相同官方签名指纹，一次构建只选一个来源，不自动切换，并将所选仓库写入产物。滚动源会随时间变化，输入校验不保证系统版本或归档字节跨时间一致；锁定复现则按各目标系统锁和已核验元数据取包，不能把两者混为一谈。

`--version` 仅用于封包日志；归档名固定为 `debian13-agent.tar.gz`。两条路径均按[构建结果](#核对构建结果)核验。封包仅在派生归档排除日志、缓存等运行残留，不使用个人 chezmoi 来源。保留许可及归属文件；内部交付不等于获准对外再分发。Better Paseo 出厂关闭，启用后可访问会话及工作区、可能联网，属于非沙箱代码；权限和许可见[应用说明](assets/apps/README.md#better-paseo)。

### 复用系统层母版

`--system-cache` 是独立于单次构建和交付目录的可信本地目录。容器构建时单独挂载；首次填充和刷新需可写，后续可只读挂载并使用 `--system-cache-mode only`。未指定时不读写该缓存。

- `auto`（默认）：未命中时安装 Debian 和 Docker 软件，检查、身份清理及卸载后先保存系统层，再装配应用；命中时跳过 APT 和 Docker 仓库请求。应用装配失败后仍可复用已完成的系统层。
- `only`：只允许命中，未命中即停止，不回退联网安装；仍须校验本地官方基础归档。
- `refresh`：重新安装系统软件，适合主动获取安全更新；新归档写好后才切换 `current`，不自动检查更新或删除旧归档。

缓存键取决于基础归档 SHA-256、Docker 源、`lib/base.sh`、`assets/base/debian.sources`、`assets/base/policy-rc.d` 和缓存格式版本。系统层没有 `agent` 用户、项目应用、首次初始化状态或成品标记，不能直接封包或导入；每次须在独立 RootFS 中重新创建用户、装配当前配置和制品，再封包验收。

每个键的 `current` 指向同目录 `<SHA-256>.tar.gz`；复用前校验私有快照，清单异常或损坏即停止，不自动删除或重下。摘要只能检错，不证明来源可信；不要使用未经验证的外部共享缓存。清理前确认无构建使用，保留仍需复用的键、清单及归档。

## 核对构建结果

两种模式都包含以下文件（以 Debian 为例，Ubuntu 的归档为 `ubuntu2404-agent.tar.gz`）；完整模式还在 `files/` 下放入清单中的 7 件附件，不增加子目录。更换输出目录只改变最外层名称，RootFS 文件名固定。各档所选 Linux 选装源在归档内，Core 没有这些选装源；**不要另加 `files/optional/`**。完整包按精确文件集合验收。

```text
debian13-agent/
├── Prepare-WSL.bat
├── Prepare-WSL.ps1
├── 请先阅读.md
└── files/
    ├── debian13-agent.tar.gz
    ├── packages.json
    ├── upgrade-commands.py
    ├── SHA256SUMS.txt
    ├── 快速开始.md
    ├── 常见问题与排障.md
    └── 发行版说明.md
```

`pack` 和 Ubuntu 的 `reuse` 都从当前源码[渲染四份文档](CONTRIBUTING.md#文档维护)，不复制旧说明。`attach` 先验收 10 件基础包，再补齐并验收 17 件完整包。只交付目标产品的发行版说明，不带模板或另一份产品说明。历史 9/16 件包保留原样，用对应版本源码验收。

复现流程已经执行过离线验收。以下 Debian 示例沿用所选模式的 `OUT`；复制或移交后，将 `OUT` 设为待验收副本的实际路径：

```bash
(cd -- "${OUT:?}" && sha256sum -c files/SHA256SUMS.txt)
python3 -I -B image.py verify \
  "${OUT:?}/files/debian13-agent.tar.gz"
```

第一条按交付根目录核对 RootFS、PS1、`packages.json`、`upgrade-commands.py` 和 BAT。与包一起传输的摘要只能检错，不能单独证明来源。第二条需要 Python 3.11+、`gzip` 和对应版本的完整源码，还会检查四份文档、清单绑定、升级附件与源码的一致性、归档结构、模板、账号和未初始化状态。不启动 WSL，也不验证 Windows 程序能否运行。

完整包另执行下列离线复核：精确文件集合、四份文档与目标渲染结果、向导和两项绑定、五项校验清单、附件整包以及 Dashboard 内唯一同名 EXE、Zed 便携成员和初始设置、服务端解压后摘要。它不代替 `image.py verify` 的归档内部检查。

```bash
python3 -I -B lib/windows_assets.py verify "${OUT:?}"
```

Windows 命令的查找策略属于 **RootFS**，不属于部署向导。换包不会自动改变已导入的实例；选项 `5` 经确认只升级[命令、必要依赖与官方 Zsh 文件](docs/maintainers/UPGRADE.md#旧实例离线升级命令)，不迁移 Windows 绑定或更新母版。复核旧包时要使用该版源码，不能用新模板是否匹配来判断旧归档是否损坏。

新版母版内置 `/usr/local/share/debian13-agent/official.bundle`，首次初始化从它建立官方 `latest` 和单独的用户工作分支 `stable`。历史只取自审阅过的[白名单快照](assets/setup/official-templates.json)，构建不需访问开发者 Git 仓库。交付附件包含同源历史，升级旧实例不要求重建镜像；仅换包不会让旧归档的新装获得新版初始化逻辑。

修改官方片段时按[模板发布步骤](docs/maintainers/UPGRADE.md#旧实例离线升级命令)更新历史和附件绑定，保留旧版历史前缀与独立的 `legacyZsh` 出厂基线。最新官方快照有 18 项，其中 13 项是 Zsh 入口及片段。验收同时核对活动文件和来源，不接受含个人 `99.local.sh` 的母版。

## 从构建结果到 Windows 交付包

两产品共用下表前 6 件官方附件，最后一项按产品独立绑定。Debian 直接使用 [files/packages.json](files/packages.json)，Ubuntu 使用[合并后的交付清单](#ubuntu-完整试装包与复用)。[换包工具](update_packages.py) 的 `upstream()` 同时为发布记录预检和完整构建提供仓库、固定标签、远端文件名；完整构建按 `https://github.com/<仓库>/releases/download/<标签>/<资产名>` 下载，不查询最新版。`--reproduce` 不含这些附件，仍可按使用场景手工补件。不要把下载缓存一起分发。

| 附件 | 对应 GitHub Release / 本地来源 | 许可核对入口 |
| --- | --- | --- |
| 两个 WSL x64 MSI | `microsoft/WSL`，版本号直接作标签，`wsl.<版本>.0.x64.msi` | [2.7.14](https://github.com/microsoft/WSL/blob/2.7.14/LICENSE)、[3.0.5](https://github.com/microsoft/WSL/blob/3.0.5/LICENSE) 源码 MIT |
| Dashboard x64 ZIP | `owu/wsl-dashboard`，`v<版本>`，`WSLDashboard.<版本>.Portable.x64.zip` | [GPL-3.0](https://github.com/owu/wsl-dashboard/blob/v0.14.0/LICENSE) |
| Zed 安装包及 Linux 服务端 | `zed-industries/zed`，`v<版本>`，`Zed-x86_64.exe` 按清单落成 Scoop 文件名；服务端保留原名 | [源码与许可](https://github.com/zed-industries/zed/tree/v1.29.3#license)，另核对安装包条款与附带组件 |
| Windows Terminal | `microsoft/terminal`，从 `.msixbundle` 名取四段版本，加 `v`，资产同名 | [源码 MIT](https://github.com/microsoft/terminal/blob/v1.25.3131.0/LICENSE)，另核对微软及第三方条款 |
| Zed 便携 ZIP | 本项目制品，仅接受已绑定文件；不从第三方站点下载 | 保留 `licenses/` 内三份文件；没有额外再分发授权 |

- 选 `2` 自动打开 Dashboard 需要清单指定的 `WSLDashboard.<版本>.Portable.x64.zip`；提供离线安装时还要放入相应的 `wsl.<版本>.0.x64.msi`。
- 选 `3 → 3` 使用 Zed 需要本项目便携 ZIP；首次离线连接还要配套的 `zed-remote-server-linux-x86_64.gz`。Windows Terminal 安装包按需提供。

沿用现有清单时，可只为使用副本提供所需且与清单摘要一致的附件，但不足 7 件不能作为完整包验收。以下**在线换包仅限 Debian**：需要至少一个 WSL x64 MSI、恰好一个 Dashboard 便携 ZIP，以及要保留的可选附件。只有 Dashboard 或 Zed 不能通过换包预检。

更新前先看[换包对两个产品的影响](docs/maintainers/WINDOWS-WIZARD.md#维护者更换安装包)。工具联网核对上游发布记录，不负责下载。`--apply` 根据实际附件重写源码和交付副本的清单；缺少 Zed 三件中的任何一件都可能使 Ubuntu 基础包无法封包，即使基础包本身不带 ZIP。

核对许可、摘要和对应源码后再分发。Windows 上先打开交付根目录的 `请先阅读.md`（[源模板](docs/common/请先阅读.md)）。真实部署、导入和注销是独立步骤，不能用离线校验结果替代。

## 自行制作同版 Zed 便携包

这是**单独运行**的维护流程，不是完整构建的自动步骤。先阅读安装包条款、开源及第三方许可，确认有权静态提取并重封，才可传 `--confirm-license`。不确定时停止，不能以源码许可代替整包授权；已有内部试装确认不授权对外分发。

通用依赖为 Linux、Python 3.11+（含 `zlib`）、GNU `mv` 和 `/usr/share/common-licenses/{Apache-2.0,GPL-3}`。其他许可目录用 `--licenses DIR` 指定，文件名和字节必须匹配。`INSTALLER` 指向可信的官方 x64 安装包，按 [zed.sha256](files/packages.json) 核对，**不运行安装包**。输入使用普通文件和目录，不经链接。输出目录必须不存在，父目录须已存在，并与输入分开。

从源码根目录运行，先准备[本轮工作目录](#临时输出与正式交付)。两种模式都接受 `--distro debian-13`（默认）或 `--distro ubuntu-24.04`，以下以 Ubuntu 为例，**二选一**。把输入变量设为实际路径，不需要任何历史试制目录。

**已有可信静态提取结果**：`EXTRACTED` 下只能有 `{app}/`、`{code_GetInstallDir}/` 两棵原始程序树及 `embedded/englishLicense.rtf`。保持原相对路径，不混入个人 `data`、额外元数据或重复文件。此模式不负责隔离上一步的提取工具，也不能仅凭文件布局证明提取过程可信。

```bash
python3 -IB scripts/make_zed_portable.py \
  --distro ubuntu-24.04 --confirm-license --installer "$INSTALLER" \
  --extracted "$EXTRACTED" --output "${WORK:?}/zed-candidate"
```

**直接隔离提取**：`PE_WORK_ROOT` 指向已创建并核实归属的普通目录。工具在其下创建独立的 `zed-inno-*` 提取目录，候选 ZIP 仍输出到 `$WORK` 下。`--extract-inno` 必须与 `--pe-work-root` 同用，不能再传 `--extracted`。

```bash
python3 -IB scripts/make_zed_portable.py \
  --distro ubuntu-24.04 --confirm-license --installer "$INSTALLER" \
  --extract-inno --pe-work-root "${PE_WORK_ROOT:?}" --output "${WORK:?}/zed-candidate"
```

隔离模式需要 Linux x86_64、`/usr/bin/python3.13` 和支持无特权命名空间的 `bwrap`。提取前按[工具锁](lib/zed_extract.json)从 PyPI 获取 Binary Refinery 0.11.3、`pure-magic-rs` 0.6.2 和 `msgpack` 1.2.4，核对长度和 SHA-256 后仅临时展开。也可追加 `--tool-cache DIR`，按锁中原文件名只读使用三个本地归档，缺件或损坏不联网回退。静态解析在断网沙箱中完成，不运行 Windows PE，也不运行或模拟安装脚本。`--pe-work-root` 指向已批准的临时根，脚本在其中创建独立子目录。遇到拦截、身份变化或清理失败时停止，保留证据再核查。

首次锁定时对照 [Binary Refinery 0.11.3](https://github.com/binref/refinery/tree/ccde89b1243990dad071279ffd6dda52efb36095) 来源，814 个库 Python 文件与 PyPI 源码包逐字节一致。本批 Inno Setup 6.4.3 的 10 个程序文件和嵌入条款均与成员锁一致，脚本复现 ZIP 与已审候选逐字节一致。此结果不替代授权或实机启动验证。

### 审核与绑定

1. 两条路线都核对安装包与原始成员，加入 `assets/zed/` 的说明、CRLF 启动器及初始设置，按名称排序、固定时间压缩，再读回检查。复现已审的 1.29.3 ZIP 时，工具按旧成员摘要恢复说明中的原称呼，保持两产品的绑定不变。独立复核 16 个成员：10 个程序文件，`licenses/` 下的 `Zed-Terms.rtf`、`GPL-3.txt`、`Apache-2.0.txt`，以及 `README.md`、`Start-Zed.cmd` 和仅关闭自动更新的初始设置。确认启动目标为 `--wsl debian13-agent /home/agent` 或 `--wsl ubuntu2404-agent /home/agent`。
2. 运行 `sha256sum "${WORK:?}/zed-candidate/"*.zip`，与对应产品的**独立已审摘要**比较。Ubuntu 另输出 `.review.sha256`，可运行 `(cd -- "${WORK:?}/zed-candidate" && sha256sum -c *.review.sha256)` 检错，不能据此证明来源。不同压缩库可能产生不同整包摘要。制作成功不会更改清单、缓存或交付物。
3. 整包与绑定一致且获准使用时，只把 ZIP 按原名放入[对应缓存](#发行版参数与候选限制)，不要把审核记录混入 7 件附件。任何不一致都先停止，重新审查来源、许可、完整构建号、程序、文本及设置，不能只改交付清单。

**Ubuntu** 只派生启动器和说明。现有已审 ZIP 内 README 的“未接入部署向导”是候选阶段文字；现在由外层向导绑定，不要改包。若经授权更新，独立复审后维护 `files/zed.ubuntu-24.04.json` 的文件名、整包与两项文本摘要、共享输入及设置摘要，再复核并更新 `lib/windows_assets.py` 中锁文件的字节摘要。运行 `bash build.sh --distro ubuntu-24.04 --check-target --full`，重新装配新副本并执行[两项验收](#ubuntu-完整试装包与复用)。不要向 Debian 换包工具传 Ubuntu ZIP。

**Debian** 仅在同版、成员不变而整包摘要不同的情况下，才使用 `--portable-sha256`。独立复核来源、成员和新摘要后，将未发布交付副本放在 `$WORK/candidate-delivery/`（可从 10 件基础包开始），在其 `files/` 中备齐其余 6 件和候选 ZIP，不要改旧包。先联网预检：

```bash
python3 -I -B update_packages.py "${WORK:?}/candidate-delivery" \
  --portable-sha256 '<独立复核的64位小写SHA-256>'
```

确认只换同版 ZIP 摘要，才在同一命令加 `--apply` 更新源码和该副本，再运行两项 `verify`，按新绑定补齐缓存。缺件、成员变化、默认项或其他版本变动都不能通过这个参数放行。需要升级程序版本时走[常规换包审查](docs/maintainers/WINDOWS-WIZARD.md#维护者更换安装包)，不得把交付盘的摘要直接抄入源码。

## 版本、缓存和重试

**复现的是软件版本和出厂配置，不保证归档逐字节一致。** 编译工具链、文件时间和压缩元数据可能不同。若要求完全相同的 SHA-256，请保留原归档及其可信摘要，不要靠重新压缩得到相同字节。

- [基础归档摘要](build.sh)与[系统锁](lib/system.lock)一起确定系统包。锁的六列是包名、版本、架构、自动安装标记、SHA-256 和地址；末两列为 `-` 表示由基础归档提供。Snapshot 文件标识仅用于定位。安装后比对完整的包名、版本和架构，副本仍保留正常的 APT 源。
- [应用锁](lib/app-locks/)、[应用摘要](assets/apps/provision.py)、[组件锁](components.lock.json)和[技能锁](assets/apps/magpie-skills.lock.json)固定其他输入。上游缺件或摘要不符会停止，不自动换版。主动升级时还要复核依赖、许可和安全更新。
- 普通用户的下载缓存为源码根目录下 `.tmp/debian13-agent-reproduce/`；以 root 调用时为 `.tmp/debian13-agent-reproduce-root/`。同一缓存有独占锁。遇到占用时先确认其他构建是否结束，保留可复用的缓存。它与维护流程的[系统层缓存](#复用系统层母版)不是同一套机制。
- Windows 附件缓存使用同级的 `.tmp/debian13-agent-reproduce-windows/`（root 入口为 `.tmp/debian13-agent-reproduce-root-windows/`）。它与附件暂存目录都不挂入执行 npm 安装脚本的容器。完整模式要求清单中恰好两个 WSL 版本；常规换包和 10 件基础包模式仍可使用其他数量。供向导解压的 ZIP 仅用不加密的 Stored 或 Deflate。
- 修复失败原因后，确认输出目录仍不存在，再执行原命令。若终端报告清理失败，按本轮日志里的路径和容器标签检查残留，勿清空共享缓存或执行全局清理。
