# 匿名核验与离线装配 Debian 瘦种子

**Debian 13 amd64 首个公开瘦种子已登记，可匿名拉取。** 构建提交为 `b86471a`，后端为 `docker-locked`。核对[登记表](../../lib/public_seed.py)、[审核记录](audit/debian-core-b86471a.json)和[对应源码 Release](https://github.com/shiratori3/wsl-agent-image/releases/tag/debian13-sources-4ec0643d6432)后，从可信渠道确认下列登记摘要，再按[匿名拉取](#匿名拉取)操作：

```bash
RELEASE_SHA=8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf
```

仅独立包 `ghcr.io/shiratori3/wsl-agent-image-core-public` 公开。Full 仍为私有，现有[预构建制品试装限制](../../SOURCES.md#预构建制品的试装范围)不变。不要把既有私有包改为公开：GitHub 公开容器包后不能改回私有。

本项目由个人免费维护，不是 Debian、Docker 或 Git 官方产品，也未获其背书。公开前须核对[系统与许可基线](audit/debian-core.md)，分别获得正式构建和公开上传授权。

相关 KVM 和断网客体 CI 均为零制品试构建；历史输出摘要不能代替真实底座、正式构建结果或签核。

## 信任与投影

仅认独立预留的 `ghcr.io/shiratori3/wsl-agent-image-core-public`、`debian-13/amd64/public-seed`。瘦种子由可信、未初始化的 Debian Core 投影而来，保留系统、账号骨架和项目配置，移除应用运行树及 Lightpanda 等应用原件；不是可直接导入的 RootFS，也不是第四档。公开路线不使用[私有种子工作流](SEEDS.md)的凭据或审批机制。

维护者核对 Git 来源、构建提交、锁、结果、投影差异、许可及源码提供方式，记录证据并固定摘要。使用者先通过可信渠道取得完整源码和锁，再从独立于 GHCR 的可信渠道取得登记记录 SHA-256。`APPROVED_RELEASES` 只接受该外部摘要唯一匹配的本地登记；不接受任意 URL、标签或外部记录文件。下载器不判断法律结论、不代替 Git 验签。撤销须更新登记及外部固定值，离线旧副本不会自动得知。

登记记录按实际后端绑定来源、目标、构建提交、后端配方和锁、Core 归档、投影配方与种子字节数和 SHA-256、OCI 清单摘要及维护者审核记录摘要。`docker-locked` 与 `mkosi-v26` 的身份和配方独立，不能互相借用结果或签核。维护者必须核对实际构建出处；摘要与结构校验不能证明该出处。审核记录应覆盖来源、结果、投影配方、许可与源码、发布依据及匿名回读；不能把最终登记摘要写回自身证据形成循环。审核记录不是第二个人的签名。

外层登记格式仍为 `wsl-agent-public-seed-release-v2`。`result.format` 为 `wsl-agent-docker-core-v1` 时，后端是 `docker-locked`，用 `public_projection.docker_result(core_sha)` 复算；`wsl-agent-mkosi-result-v1` 对应 `mkosi-v26`。OCI 注解分别绑定 `backend`、后端配方、投影配方和结果摘要；`review_sha256` 位于外层登记而非结果内，避免循环绑定。无论哪个后端，维护者都须另行核实实际构建出处。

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

公开上传入口 `scripts/push_public_seed.py` 仅针对独立公开包，不使用或改变私有包的可见性、凭据及权限。维护者先核实授权、构建出处、后端结果、投影、许可与[源码附件](audit/debian-core-system.md#源码附件发布路径)，按独立可信摘要执行只读预检；`SEED_SHA` 是种子归档摘要，`CORE_SHA` 是可信 Docker Core 归档摘要，`COMMIT` 是构建源码完整提交：

```bash
python3 -IBS scripts/push_public_seed.py \
  --seed "$SEED" --seed-sha256 "$SEED_SHA" --revision "$COMMIT" \
  --core-sha256 "$CORE_SHA" --chunk-mib 4 --timeout 60 --retries 3 --dry-run
```

mkosi 路线以 `--result "$RESULT" --result-sha256 "$RESULT_SHA"` 替换 `--core-sha256 "$CORE_SHA"`，两种来源互斥；`RESULT_SHA` 绑定可信结果记录，不是 Core 或种子归档摘要。预检不读令牌、不联网，不是上传成功或发布许可。正式上传须另获明确授权，仅在本地交互终端隐藏输入令牌或通过管道使用 `--token-stdin`；不得把令牌写入命令参数、日志或文档。按摘要核对结果，并按登记流程另行匿名回读；失败不得表述为未发生上传或已通过验收。不要因权限或能力不明改写私有包。

分片范围为 1–4 MiB，默认 4 MiB。实测 GHCR 拒绝 8 MiB 的 PATCH（HTTP 416），同样的 `Content-Range` 格式下连续两个 4 MiB 分片均获确认。416 日志中的范围、最小长度和错误分类仅供诊断，不作为续传依据。

`--timeout` 为每次套接字操作的超时秒数，`--retries` 限制每个对象的恢复次数。只在当前进程内按服务端确认的偏移续传，不持久化会话地址。偏移不明或倒退、摘要不符、重定向或不能确认清单写入时停止，先核对远端状态。工具不设置包可见性。

### 维护者首次匿名回读

新版本登记前不能用下节的消费命令，也不要创建临时登记。取得授权且确认独立包公开后，在不带写入凭据的环境中使用[匿名只读客户端](../../lib/public_seed_registry.py)的 `PublicRegistry`：

1. 从已审核的构建提交、结果、大小与种子摘要复算 `public_seed.manifest(...)`。其 SHA-256 必须与上传前独立留存的清单摘要及上传回执一致。按该摘要调用 `manifest`，逐字节比对响应。
2. 在空的 `0700` 私有目录，用 `download` 分别按已核准的摘要与大小取回配置和种子。核对配置恰为 `{}`，按种子独立摘要执行 `public_projection.verify`；不执行下载内容。
3. 保存脱敏回读结果及对应源码公开下载证据，复核后计算 `review_sha256`，最后登记并独立发布登记摘要。这项检查不授予消费资格；任何一步失败都不登记。

## 匿名拉取

仅在获准发布并登记后使用。客户端向固定 GHCR token 端点申请只读权限，不读取 PAT、Docker 登录态或 `.netrc`；只允许预定的 blob 跳转且不携带认证头。客户端重建并逐字节比较 OCI 清单，按登记的大小和 SHA-256 接收唯一的 `debian13-public-seed.tar.gz`，静态复核标记、账号、模板、系统包、属主及通知。核验成功才发布到不存在的目标目录；不解包或执行归档。

在获准的独占 Linux Colab 运行时，使用本地磁盘而非 Drive/FUSE；需要可信完整源码、Python 3.11+、系统 CA、`/proc` 和 GNU `mv`，不需要 GitHub 登录或 Secrets。先确认源码可提供给该外部运行时。以下使用既已创建的私有 `0700` 工作目录 `$WORK`：

```bash
set -euo pipefail
python3 -IBS scripts/pull_public_core.py \
  --release-sha256 "$RELEASE_SHA" --output "$WORK/verified"
```

`RELEASE_SHA` 是独立渠道提供的登记记录摘要，不是个人令牌或归档摘要。输出父目录须本人所有、无链接、无并发写入，目标不存在；验收归档为 `0600`。单次下载遇断流等瞬态错误最多重试三次，每次重新取得匿名授权和跳转地址。非零偏移只接受精确匹配的 `206` 范围响应，最终仍核对完整长度和 SHA-256。不能跨进程续传；中断后先确认没有活动进程，按归属清理残留，不消费 `.seed-*` 暂存文件。

## 补齐缓存并离线装配

以普通 Linux 用户使用可信源码和私有工作目录。缓存不齐时，另获联网授权后取得锁定的 Core 应用原件与两个固定提交的 Git bundle；已有完整缓存可跳过预取，损坏即停止，不混用 Ubuntu 缓存。以下 `WORK` 为本轮私有工作区的绝对路径，`RELEASE_SHA` 同上，`$WORK/core` 必须不存在。任一步失败即停止，不验收旧输出。

```bash
set -euo pipefail
cache="$PWD/.tmp/debian13-agent-reproduce"
mkdir -m 700 -p "$cache"
python3 -IBS lib/public_projection.py prefetch --cache "$cache"
python3 -IBS image.py archive --distro debian-13 --profile core \
  --seed "$WORK/verified/debian13-public-seed.tar.gz" \
  --public-release-sha256 "$RELEASE_SHA" --cache "$cache" --output "$WORK/core"
python3 -IB image.py verify --distro debian-13 --profile core \
  "$WORK/core/files/debian13-agent.tar.gz"
```

`archive` 不联网，按锁从本地缓存装入应用并核验完整成品；公开种子不含 Lightpanda，最终档位从缓存装入。Agent 需额外应用与组件，Full 仅限私有环境，另需完整缓存、技能及受信运行层和独立摘要。UID 为 0 时不得绕过普通用户装配限制。

### 未登记种子的本地或 Colab 消费

仅用于**未发布、可信**的瘦种子：本地或另获授权的独占 Colab Linux 运行时均可使用同一组命令。运行前须通过独立可信渠道取得种子归档 SHA-256（`SEED_SHA`），核实其来源与实际构建出处；不要从待验同目录文件建立信任。源码、缓存和种子提供给外部运行时须另获授权。Colab 默认 root 时不得用它装配，须采用获准且满足普通用户限制的环境；输出父目录须本人所有、无链接且禁止组或其他人写入，目标不存在。

在源码根运行；`WORK` 为绝对路径，`$WORK/projected/debian13-public-seed.tar.gz` 是可信种子普通文件，缓存已按锁备齐。缺件时只有另获联网授权才可执行上节 `prefetch`；装配本身不联网：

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

两端各自在新工作目录下导出（`SIDE` 对应 `LOCAL` 或 `COLAB`，`ARCHIVE` 为已验收归档）。只传递获准共享的清单，将两份清单放在可信端的同一私有目录再比较：

```bash
set -euo pipefail
set -C
python3 -IB lib/rootfs_manifest.py export "$ARCHIVE" > "$WORK/$SIDE.json"
# 两份清单均已就位后，仅在可信端执行：
python3 -IB lib/rootfs_manifest.py compare "$WORK/LOCAL.json" "$WORK/COLAB.json"
```

比较路径、类型、内容摘要、大小、权限、数值属主及链接目标。仅对 Zinit 和 Powerlevel10k 的 `.git/index`，检查 Git v2 文件头、条目边界和尾部校验和后，在内存中忽略每条记录前 24 字节的 `ctime`、`mtime`、设备号和 inode。其余条目和扩展字节均计入摘要，不改写索引，也不代替 Git 完整性检查。

`PASS` 表示清单一致；差异返回非零并报告总数及前 20 项。工具不比较 tar 顺序、成员时间戳、扩展属性、ACL 或 gzip 封装。压缩归档不要求同一 SHA-256；比较通过也不证明 WSL 启动、应用兼容性、来源或分发许可。
