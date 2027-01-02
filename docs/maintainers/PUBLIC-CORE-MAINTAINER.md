# Debian 公开瘦种子维护手册

面向维护者：先看[普通用户的匿名拉取与装配](PUBLIC-CORE.md#匿名拉取)，再按需查阅[下载校验与中断处理](#下载校验与中断处理)、[未登记种子消费](#未登记种子的本地或-colab-消费)、[同底座结果比较](#同底座结果比较)、[信任与投影](#信任与投影)和[公开包上传](#公开包上传)。

## 消费与实测背景

本文的匿名拉取、公开上传和登记流程仅适用于 Debian 13。Ubuntu 24.04 仅本人使用[本地种子](../../BUILD.md#ubuntu-本地瘦种子)或[私有 GHCR](SEEDS.md#colab-仅拉取-core)，[公开登记表](../../lib/noble_public_seed.py)保持为空。离线 OCI 校验不代表已上传，也不授权发布。

Debian 13 amd64 瘦种子已发布到 `ghcr.io/shiratori3/wsl-agent-image-core-public`，是系统底座，不能直接导入 WSL。公开消费前通过独立可信渠道确认登记记录摘要，并对照[登记表](../../lib/public_seed.py)和[审核记录](audit/debian-core-b86471a.json)；[对应源码 Release](https://github.com/shiratori3/wsl-agent-image/releases/tag/debian13-sources-4ec0643d6432) 提供约 592 MiB 的 Debian 源码原件，装配时无需下载。登记摘要不是令牌或种子归档摘要：

```bash
RELEASE_SHA=8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf
```

Linux x86-64 或 WSL2 的本地磁盘需要可信源码（含 `scripts/prefetch_public.py`）、Python 3.11+、系统 CA、Git、GNU `mv` 和 `gzip` 及可用的 `/proc`。从设置摘要、拉取到装配均在仓库根以同一普通用户执行；工作目录须本人所有、无链接、无并发写入，目标不存在，验证后的种子权限为 `0600`。不需要 Docker、GitHub 账号或 PAT。预取需要联网，但不下载系统包或生成运行层，也不需要宿主 Node 或 npm；`--check-only`、装配和验收不联网。

缓存使用空目录或 Debian 13 专用缓存，权限设为 `0700`，路径不经过符号链接且禁止其他人写入，不与 Ubuntu 缓存或 Windows 附件混用。补齐 Git 需要 `/usr/bin/git` 和 `/usr/bin/prlimit`。Git 和技能裁剪子进程还须能通过 `/proc/<父进程 PID>/fd/` 访问持锁的暂存区。不改用共享盘或放宽系统访问限制。

原件优先用 `O_TMPFILE` 匿名暂存。仅当打开匿名文件返回 `EOPNOTSUPP`、`ENOTSUP`、`EINVAL` 或 `EISDIR` 时，才在同一个本人所有的 `0700` 父目录内独占创建随机 `.part-` 文件（`0600`）。权限不足、空间不足和发布失败不触发回退。两条路径都要求本地文件系统支持硬链接：先校验并同步文件，再以不覆盖方式发布，移除具名暂存后同步目录。异常退出时尝试清理本次暂存；断电、`SIGKILL` 或 `清理具名暂存` 失败可能留下隐藏文件，甚至使已发布目标仍有两个硬链接。缓存会拒绝多链接文件，须停止并发任务、确认归属和链接关系后逐项处理，再执行 `--check-only`，不批量删除。

Core 需要 21 件普通原件及两个固定提交的 Git bundle；Agent 增加 7 件，含四份许可或通知。两档不需要生成 Full 运行层。Lightpanda 从缓存装入，不在公开种子中。输出目录必须为新目录，任一步失败都不要沿用旧输出。Full 仅限本人自用，请勿对外分发成品；运行层默认强制 Landlock ABI ≥ 6，WSL2 也要检查实际内核能力，不自动回退。仅无敏感数据的临时隔离环境可显式选择[例外及其代价](PUBLIC-CORE.md#full-从空缓存生成)。运行层仅含两份运行归档和清单，不能代替其余原件缓存；生成后应检查日志并独立保存 `RUNTIME_SHA256`，不能从待验目录临时计算可信值。详见[共享运行层](../../BUILD.md#full-共享运行层)。

使用 Colab 时选择自己的独占 CPU 运行时和本地磁盘，不挂载 Drive，不传入 Secrets；默认 root 时先切换到普通账号。不同 `!` 命令不会保留 Bash 变量，可将摘要、拉取和装配命令放在同一个 `%%bash` 单元。先确认有权向该平台提供源码、缓存和种子。结束前保存所需成品、日志和清单，独立核对下载文件的摘要，不只看终端输出；无论成功与否，最后停止运行时并确认会话结束。

- **Core · Colab**：使用提交 `4d88c38` 和旧入口 `lib/public_projection.py prefetch`，从匿名拉取到导出清单约 5 分钟。两端各有 28,562 个成员，28,558 项一致。严格比较未通过：Zinit 的两套不同名 Git pack 各含 `.pack`、`.idx`、`.rev`，共 6 条路径，另有应用 `SHA256SUMS` 一处差异。未取回云端校验表原件，不能断言其差异由重打包导致。
- **Agent · Colab**：`551e7f7` 首次免 PAT 完成匿名拉取、预取、装配和静态验收，共约 6 分 15 秒。`overlayfs` 空缓存约 49 秒取得 28 件普通原件和两个 Git bundle，30 件均为 `0600`、单硬链接，无 `.part-*` 残留。`--check-only` 通过后，无 Docker 离线装配得到 984,398,619 字节（约 984 MB）、28,577 个成员的归档。独立 `image.py verify` 通过，`sha256sum -c files/SHA256SUMS.txt` 五项全部通过。未在云端启动 WSL。
- **Full · Colab**：`b81d712` 免 PAT 从 `overlayfs` 空缓存预取 62 件普通原件、两个 Git bundle 和 882 件 npm 原件，并裁剪 28 项技能，耗时约 93 秒，预取器下载重试日志为 0 条。946 件均为本人所有的 `0600` 单链接常规文件，无额外文件及 `.part-*` 残留，`--check-only` 通过。技能派生包不计入缓存。
- **Full · Colab**：2027-01-01，`e95c170` 在普通账号、空缓存且不挂载 Drive 或 Docker socket 的标准 CPU 会话中，公开拉取 Debian 种子，预取并复验 946 件；Landlock 为 `ENOSYS`，默认门禁退出 1。显式 `--allow-no-landlock` 后运行层构建与校验通过，Debian Full 的归档、校验表和静态检查通过。随后恢复干净源码并确认无构建进程，才以临时加密授权接收本人私有 Ubuntu Core，同一运行层装配 Ubuntu Full，归档、校验表和静态检查通过。两者均非 WSL 实装；会话已停止。
- **Full · 本机 WSL2**：`4d88c38` 在 Landlock ABI 7 下复用已有缓存，从生成运行层到装配、静态验收和导出清单共约 5 分 51 秒，全程未使用 Docker。另一次临时 WSL 副本实测使用 OpenCode 2.6.7：原副本占用 `49374` 时新副本自动选用 `51663`，两次冷启动后仍沿用该端口。Qoder、Trae、WorkBuddy、小浣熊和 Better Paseo 出厂均关闭；首次初始化启用前四款，Better Paseo 另行按需开启后关闭。此记录不代表后续 AGY 1.6.4 候选已重新导入实测。

插件实测限于开关和加载状态。小浣熊曾返回 HTTP 401，Better Paseo 停止日志中出现 `failed`，未确认实际会话复用或供应商调用成功。

**运行层门禁**：历史 `b81d712` 实测的 Colab 标准 CPU 容器（Linux `6.6.159+`）查询 Landlock 返回 `ENOSYS`，默认构建退出 1，未生成输出。`e95c170` 的例外不改变默认要求：它失去 Landlock 文件系统和跨域信号隔离，仍强制 seccomp，仅适用于无敏感数据的临时隔离环境；不可把私有运行层上传到公共运行时。

Windows PowerShell 5.1 向导实机、真实供应商账号登录和 Ubuntu 完整镜像实装仍未验证。相关 KVM 和断网客体 CI 均为零制品试构建；历史结果不能代替真实底座、正式构建结果或签核。

**Notebook 实测（2027-01-02，`89624f2`）**：一个官方标准 CPU 会话，从表单默认值执行构建单元，两次独立空缓存装配 Agent，均通过 `image.py verify`、`sha256sum -c`、ZIP 成员数、完整性与外层摘要复核。基础包 10 件，ZIP 984,617,765 字节；含五件 Windows 附件的完整包 15 件，ZIP 1,664,064,286 字节，另核对 Winc 0.4.408 摘要。Full 的 Landlock 查询返回 `-1`，未勾选例外时在下载前停止。停止实例后服务端活动会话数为 0。未测试浏览器传输或挂载 Drive，不代表后续提交的交付包已在云端重测。

### Full 预取内容

Full 比 Agent 多 12 件应用、模型和许可、19 件组件原件及 3 份技能快照，共 62 件普通原件，另有两个 Git bundle 和 882 个按 SHA-512 去重的 npm 原件。

预取器从已校验的 Better Paseo 源码读取第三份锁，与 Paseo、DSH 的锁一起筛选 Linux x64 glibc 生产依赖。Python 直接下载 tarball 到 `apps/npm/_cacache/content-v2/sha512`，不运行 `npm ci`、生命周期脚本或插件。三份技能快照在私有暂存区离线裁剪并检查 28 个派生包，随后清理；正式装配会再次裁剪。`--check-only` 不生成技能包，遇到缺失、损坏或不安全的缓存项会报错，不会覆盖文件。

### 下载校验与中断处理

`scripts/prefetch_public.py` 对普通原件和 npm 下载仅报告锁内文件名、阶段、受信主机、HTTP 状态、异常类别、系统错误号、已收字节和尝试次数。`HTTP=-` 表示当前阶段还没有取得有效响应码，不代表请求已发出。例如 `打开匿名暂存` 失败发生在联网前，应先核对缓存文件系统；`摘要校验` 失败时不要改锁或把下载残件当作缓存。`发布后同步目录` 失败时文件可能已发布，先用 `--check-only` 核对。排障时不要粘贴签名链接、请求头或认证信息。

每个原件最多尝试三次。GitHub 附件受信跳转主机的带查询串地址返回 401、403 或 618 时，重新向原始锁地址请求跳转，不主动复用旧签名地址，不向原站的权限错误追加认证。跳转越界、协议降级、响应长度头冲突、摘要不符及本地写入失败均不按瞬态网络故障重试。

客户端向固定 GHCR token 端点申请只读权限，不读取 PAT、Docker 登录态或 `.netrc`；只允许预定的 blob 跳转且不携带认证头。客户端重建并逐字节比较 OCI 清单，按登记的大小和 SHA-256 接收唯一的 `debian13-public-seed.tar.gz`，静态复核标记、账号、模板、系统包、属主及通知。核验成功才写入最终目录，不解包或执行归档。

单次下载遇断流等瞬态错误最多重试三次，每次重新取得匿名授权和跳转地址。非零偏移只接受精确匹配的 `206` 范围响应，最终仍核对完整长度和 SHA-256。不能跨进程续传；中断后先确认没有活动进程，只清理自己此次创建的暂存文件。

### 未登记种子的本地或 Colab 消费

以下仅用于测试**未发布、可信**的瘦种子。普通用户复现公开版本请用[匿名拉取](PUBLIC-CORE.md#匿名拉取)。测试前从独立可信渠道取得种子归档 SHA-256（`SEED_SHA`），核实来源与实际构建出处，不要从待验同目录文件建立信任。使用自己的独占 Colab 运行时前，请确认你有权将源码、缓存和种子交给该平台。装配不能以 root 运行；输出父目录须本人所有、无链接且禁止组或其他人写入，目标不存在。

在源码根运行；`WORK` 为绝对路径，`$WORK/projected/debian13-public-seed.tar.gz` 是可信种子普通文件。下例复用已有的 Debian 缓存；若使用前面的独立工作区，改用 `cache="$WORK/cache"`。缺件时用 `python3 -IBS scripts/prefetch_public.py --profile core --cache "$cache"` 联网补齐；装配本身不联网：

```bash
set -euo pipefail
cache="$PWD/.tmp/debian13-agent-reproduce"
python3 -IBS image.py archive --distro debian-13 --profile core \
  --seed "$WORK/projected/debian13-public-seed.tar.gz" \
  --public-seed-sha256 "$SEED_SHA" --cache "$cache" --output "$WORK/core-local"
python3 -IB image.py verify --distro debian-13 --profile core \
  "$WORK/core-local/files/debian13-agent.tar.gz"
```

三种信任参数严格互斥：`--seed-sha256` 绑定原名完整 Core 归档；`--public-release-sha256` 绑定已登记公开记录；`--public-seed-sha256` 只绑定瘦种子归档字节。限未发布验收是使用约定：本地摘要入口不查询登记表，无法判断相同字节是否已发布。公开消费须走登记入口。静态校验不证明构建出处、实际运行或分发权，也不授权 GHCR 发布或云端运行。

归档装配内部生成的 `licenses.tar.gz` 已固定 gzip `mtime=0`，无需额外命令；这不保证最终成品逐字节相同。

## 同底座结果比较

本地和 Colab 应使用**同一真实底座**、相同源码锁、档位和可信输入，分别对各自生成的归档运行匹配的 `image.py verify`。记录两端 Git、Python 版本及装配用户的 UID/GID。Git 锁定的是提交，不是 bundle 原始字节；重打包可能影响 `SHA256SUMS`，这类差异不能忽略。

两端各自在新工作目录下导出（`SIDE` 对应 `LOCAL` 或 `COLAB`，`ARCHIVE` 为已验收归档）。确认清单可以共享后，只传递清单，不传镜像。将两份清单放在可信端的同一私有目录再比较：

```bash
set -euo pipefail
set -C
python3 -IB lib/rootfs_manifest.py export "$ARCHIVE" > "$WORK/$SIDE.json"
# 两份清单均已就位后，仅在可信端执行：
python3 -IB lib/rootfs_manifest.py compare "$WORK/LOCAL.json" "$WORK/COLAB.json"
```

比较路径、类型、内容摘要、大小、权限、数值属主及链接目标。仅对 Zinit 和 Powerlevel10k 的 `.git/index`，检查 Git v2 文件头、条目边界和尾部校验和后，在内存中忽略每条记录前 24 字节的 `ctime`、`mtime`、设备号和 inode。其余条目和扩展字节均计入摘要，不改写索引，也不代替 Git 完整性检查。

`PASS` 表示清单一致；差异返回非零并报告总数及前 20 项。工具不比较 tar 顺序、成员时间戳、扩展属性、ACL 或 gzip 封装。压缩归档不要求同一 SHA-256；比较通过也不证明 WSL 启动、应用兼容性、来源或分发许可。

## 信任与投影

以下供维护者使用。首个公开种子的构建提交为 `b86471a`，后端为 `docker-locked`。从头构建 Debian 或 Ubuntu 请走 [Docker 构建入口](../../README.md#从源码构建)。

本项目由个人免费维护，不是 Debian、Docker 或 Git 官方产品，也未获其背书。公开前须核对[系统与许可基线](audit/debian-core.md)，分别获得正式构建和公开上传授权。Full 仍为私有，现有[预构建制品试装限制](../../SOURCES.md#预构建制品的试装范围)不变。不要把既有私有包改为公开：GitHub 公开容器包后不能改回私有。

仅认独立预留的 `ghcr.io/shiratori3/wsl-agent-image-core-public`、`debian-13/amd64/public-seed`。瘦种子由可信、未初始化的 Debian Core 投影而来，保留系统、账号骨架和项目配置，移除应用运行树及 Lightpanda 等应用原件；不是可直接导入的 RootFS，也不是第四档。公开路线不使用[私有种子工作流](SEEDS.md)的凭据或审批机制。

维护者核对 Git 来源、构建提交、锁、结果、投影差异、许可及源码提供方式，记录证据并固定摘要。使用者先通过可信渠道取得完整源码和锁，再从独立于 GHCR 的可信渠道取得登记记录 SHA-256。`APPROVED_RELEASES` 只接受该外部摘要唯一匹配的本地登记；不接受任意 URL、标签或外部记录文件。下载器不判断法律结论、不代替 Git 验签。撤销须更新登记及外部固定值，离线旧副本不会自动得知。

登记记录按实际后端绑定来源、目标、构建提交、后端配方和锁、Core 归档、投影配方与种子字节数和 SHA-256、OCI 清单摘要及维护者审核记录摘要。`docker-locked` 与 `mkosi-v26` 的身份和配方独立，不能互相借用结果或签核。维护者必须核对实际构建出处；摘要与结构校验不能证明该出处。审核记录应覆盖来源、结果、投影配方、许可与源码、发布依据及匿名回读；不能把最终登记摘要写回自身证据形成循环。审核记录不是第二个人的签名。

### 种子生命周期

按发行版和种子类型分别维护。`main` 只支持 Current 与 Previous，升级或撤销时人工更新登记和独立信任记录。

| 状态 | 维护范围 |
| --- | --- |
| Current | 完整支持，验证拉取、装配和新版本发布流程。 |
| Previous | 保留消费兼容与必要修复，不重签旧制品。 |
| Archived | 移出主分支登记，通过对应 Git Tag 和不可变发布清单独立复现。 |
| Retired | 停止主分支兼容，不再承诺复现或提供制品。 |

消费 `b86471a` 时，[登记校验](../../lib/public_seed.py)核对固定的审核记录摘要，以记录中的投影身份重建唯一允许的 OCI 清单，再核对归档长度、摘要及 `debian13-public-seed-v2` 内部契约。匿名拉取仅访问指定公开包，不使用私有包的数字 ID 或凭据。离线验收不证明此刻的远端可见性。系统锁、发行版、未初始化状态、文件权限和必要文件任一不符，都不能靠登记摘要放行。

历史构建配方只在对应 Git Tag 上复算。归档前先核实该标签指向审核提交并保存不可变发布清单；缺标签时不得宣称已归档。`main` 不回填旧文件摘要，也不从当前构建脚本或组件锁逆推历史配方。新投影仍使用当前源码；纯 Windows 交付说明和升级附件不参与 Core 配方，实际控制 Linux 构建的混合脚本仍受约束。

选装制品按当前锁预取和验收。Full 运行层另按当前配方与独立可信摘要验收；修改插件或运行层配方后须重新生成并独立保存新摘要。

外层登记格式仍为 `wsl-agent-public-seed-release-v2`。新建登记时，`result.format` 为 `wsl-agent-docker-core-v1` 的结果用 `public_projection.docker_result(core_sha)` 复算；`wsl-agent-mkosi-result-v1` 对应 `mkosi-v26`。OCI 注解分别绑定 `backend`、后端配方、投影配方和结果摘要；`review_sha256` 位于外层登记而非结果内，避免循环绑定。无论哪个后端，维护者都须另行核实实际构建出处。

### Docker 锁定 Core 投影

真实构建和运行地点各须另获授权；在可信 Linux amd64 Docker 构建环境中，使用私有工作目录 `$WORK`，输出目录事先不得存在：

```bash
set -euo pipefail
bash build.sh --distro debian-13 --profile core --reproduce "$WORK/docker-core"
python3 -IB image.py verify --distro debian-13 --profile core \
  "$WORK/docker-core/files/debian13-agent.tar.gz"
python3 -IBS lib/public_projection.py project \
  --core "$WORK/docker-core/files/debian13-agent.tar.gz" \
  --core-sha256 "$CORE_SHA" --output "$WORK/projected"
```

`WORK` 和 Core 路径须为绝对路径；`CORE_SHA` 是独立可信渠道确认的 Core **归档** SHA-256。维护者还须核对实际构建来源、源码提交、Docker 锁定配方与输入、未初始化状态及输出，不能从同目录自报摘要推定来源。项目不接受把已登录实例或系统基线当 Core。输出的种子摘要须在审阅后独立保管；非发布用途亦需明确可信来源。

### 既有 mkosi v26 投影

旧入口不变。另获授权后，在可信源码根以普通用户对正式 Core 结果投影。`SOURCE_DIR` 含 `mkosi-result.json`、`core.tar.gz`，`RESULT_SHA` 是独立核准的结果记录摘要；输出父目录应私有，目标须不存在：

```bash
set -euo pipefail
python3 -IBS lib/public_projection.py project --source "$SOURCE_DIR" \
  --result-sha256 "$RESULT_SHA" --output "$WORK/projected"
```

[投影器](../../lib/public_projection.py)校验完整 Core 的系统锁、账号、配置和属主，移除应用运行树、相关链接、许可和源码包，使用 `debian13-public-seed-v2` 标记并补入 Docker 七份许可与通知原文。两产品不装 Chromium，也不在装配时恢复。核对候选范围及实际源码提供方式后才考虑发布；不要公开整个工作目录。

## 公开包上传

公开上传入口 `scripts/push_public_seed.py` 仅针对独立公开包，不使用或改变私有包的可见性、凭据及权限。维护者先核实授权、构建出处、后端结果、投影、许可与[源码附件](audit/debian-core-system.md#源码附件发布路径)，按独立可信摘要执行离线预检。预检会在 `.tmp/` 私有暂存区复制种子，不上传。`SEED_SHA` 是种子归档摘要，`CORE_SHA` 是可信 Docker Core 归档摘要，`COMMIT` 是构建源码完整提交：

```bash
python3 -IBS scripts/push_public_seed.py \
  --seed "$SEED" --seed-sha256 "$SEED_SHA" --revision "$COMMIT" \
  --core-sha256 "$CORE_SHA" --chunk-mib 4 --timeout 60 --retries 3 --dry-run
```

mkosi 路线以 `--result "$RESULT" --result-sha256 "$RESULT_SHA"` 替换 `--core-sha256 "$CORE_SHA"`，两种来源互斥；`RESULT_SHA` 绑定可信结果记录，不是 Core 或种子归档摘要。预检不读令牌、不联网，不是上传成功或发布许可。正式上传须另获明确授权，仅在本地交互终端隐藏输入令牌或通过管道使用 `--token-stdin`；不得把令牌写入命令参数、日志或文档。按摘要核对结果，并按登记流程另行匿名回读；失败不得表述为未发生上传或已通过验收。不要因权限或能力不明改写私有包。

分片范围为 1–4 MiB，默认 4 MiB。实测 GHCR 拒绝 8 MiB 的 PATCH（HTTP 416），同样的 `Content-Range` 格式下连续两个 4 MiB 分片均获确认。416 日志中的范围、最小长度和错误分类仅供诊断，不作为续传依据。

`--timeout` 为每次套接字操作的超时秒数，`--retries` 限制每个对象的恢复次数。只在当前进程内按服务端确认的偏移续传，不持久化会话地址。偏移不明或倒退、摘要不符、重定向或不能确认清单写入时停止，先核对远端状态。工具不设置包可见性。

### 维护者首次匿名回读

新版本登记前不能用[匿名拉取](PUBLIC-CORE.md#匿名拉取)中的 `scripts/pull_public_core.py`，也不要创建临时登记。取得授权且确认独立包公开后，在不带写入凭据的环境中使用[匿名只读客户端](../../lib/public_seed_registry.py)的 `PublicRegistry`：

1. 从已审核的构建提交、结果、大小与种子摘要复算 `public_seed.manifest(...)`。其 SHA-256 必须与上传前独立留存的清单摘要及上传回执一致。按该摘要调用 `manifest`，逐字节比对响应。
2. 在空的 `0700` 私有目录，用 `download` 分别按已核准的摘要与大小取回配置和种子。核对配置恰为 `{}`，按种子独立摘要执行 `public_projection.verify`；不执行下载内容。
3. 参照[审核记录](audit/debian-core-b86471a.json)保存脱敏证据和对应源码下载信息。`record` 只缺最终的 `review_sha256`；另存 `projection_sha256` 和七份原文的 `docker_notices_sha256`。`anonymous_readback` 必须准确记录 `manifest_bytes`、`empty_config`（`sha256:` 加 `{}` 的摘要），并在实测通过后将 `canonical_match`、`seed_size_and_sha256_match`、`projection_verified` 记为布尔值 `true`。
4. 以 `(json.dumps(review, ensure_ascii=False, indent=2) + "\n").encode("utf-8")` 保存独立普通文件，核对原始字节的 SHA-256 后填入登记的 `review_sha256`。用 `native_plan.digest(record)` 计算完整登记摘要 `release_sha`。在 [public_seed.py](../../lib/public_seed.py) 同步加入 `APPROVED_RELEASES` 和 `REVIEWS[release_sha]`，后者指向审核文件；不覆盖历史证据。
5. 在源码根目录离线自检，将 `RELEASE_SHA` 换为独立记录的新登记摘要。核对打印的 OCI 摘要与上传回执后，才独立发布登记摘要。任何一步失败都不要发布登记。

```bash
python3 -IBS - "$RELEASE_SHA" <<'PY'
import runpy, sys
public = runpy.run_path("lib/public_seed.py")
record, raw = public["approved"](sys.argv[1])
print(record["digest"], len(raw))
PY
```
