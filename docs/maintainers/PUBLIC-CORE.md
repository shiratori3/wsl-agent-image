# 匿名核验与离线装配 Debian 瘦种子

**当前没有可拉取的获准版本。** [登记表](../../lib/public_seed.py)为空，拉取入口在联网前拒绝。本文不是发布授权或已上线声明；现有[预构建制品试装限制](../../SOURCES.md#预构建制品的试装范围)不变。不要把既有私有包改为公开：GitHub 公开容器包后不能改回私有。

本项目由个人免费维护，不是 Debian、Docker 或 Git 官方产品，也未获其背书。公开前须核对[系统与许可基线](audit/debian-core.md)，分别获得正式构建和公开上传授权。

相关 KVM 和断网客体 CI 均为零制品试构建；历史输出摘要不能代替真实底座、正式构建结果或签核。

## 信任与投影

仅认独立预留的 `ghcr.io/shiratori3/wsl-agent-image-core-public`、`debian-13/amd64/public-seed`。瘦种子由可信、正式、未初始化的 mkosi v26 Core 投影而来，保留系统、账号骨架和项目配置，移除应用运行树及 Lightpanda 等应用原件；不是可直接导入的 RootFS，也不是第四档。公开路线不使用[私有种子工作流](SEEDS.md)的凭据或审批机制。

维护者核对 Git 来源、构建提交、锁、结果、投影差异、许可及源码提供方式，记录证据并固定摘要。使用者先通过可信渠道取得完整源码和锁，再从独立于 GHCR 的可信渠道取得登记记录 SHA-256。`APPROVED_RELEASES` 只接受该外部摘要唯一匹配的本地登记；不接受任意 URL、标签或外部记录文件。下载器不判断法律结论、不代替 Git 验签。撤销须更新登记及外部固定值，离线旧副本不会自动得知。

登记记录绑定来源、目标、构建提交、正式 mkosi 结果、投影后的字节数和 SHA-256、OCI 清单摘要及维护者审核记录摘要。审核记录应覆盖来源、结果、投影配方、许可与源码、发布依据及匿名回读；不能把最终登记摘要写回自身证据形成循环。审核记录不是第二个人的签名。

另获授权后，在可信源码根以普通用户对正式 Core 结果投影。`SOURCE_DIR` 含 `mkosi-result.json`、`core.tar.gz`，`RESULT_SHA` 是独立核准的结果记录摘要；输出父目录应私有，目标须不存在：

```bash
set -euo pipefail
python3 -IBS lib/public_projection.py project --source "$SOURCE_DIR" \
  --result-sha256 "$RESULT_SHA" --output "$WORK/projected"
```

[投影器](../../lib/public_projection.py)校验完整 Core 的系统锁、账号、配置和属主，移除应用运行树、相关链接、许可和源码包，使用 `debian13-public-seed-v2` 标记并补入 Docker 七份许可与通知原文。两产品不装 Chromium，也不在装配时恢复。核对候选范围及实际源码提供方式后才考虑发布；不要公开整个工作目录。

## 匿名拉取

仅在获准发布并登记后使用。客户端向固定 GHCR token 端点申请只读权限，不读取 PAT、Docker 登录态或 `.netrc`；只允许预定的 blob 跳转且不携带认证头。客户端重建并逐字节比较 OCI 清单，按登记的大小和 SHA-256 接收唯一的 `debian13-public-seed.tar.gz`，静态复核标记、账号、模板、系统包、属主及通知。核验成功才发布到不存在的目标目录；不解包或执行归档。

在获准的独占 Linux Colab 运行时，使用本地磁盘而非 Drive/FUSE；需要可信完整源码、Python 3.11+、系统 CA、`/proc` 和 GNU `mv`，不需要 GitHub 登录或 Secrets。先确认源码可提供给该外部运行时。以下使用既已创建的私有 `0700` 工作目录 `$WORK`：

```bash
set -euo pipefail
python3 -IBS pull_public_core.py \
  --release-sha256 "$RELEASE_SHA" --output "$WORK/verified"
```

`RELEASE_SHA` 是独立渠道提供的登记记录摘要，不是个人令牌或归档摘要。输出父目录须本人所有、无链接、无并发写入，目标不存在；验收归档为 `0600`。中断后先确认没有活动进程，按归属清理残留，不消费 `.seed-*` 暂存文件。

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

`archive` 不联网，按锁从本地缓存装入应用并核验完整成品；公开种子不含 Lightpanda，最终档位从缓存装入。`--seed-sha256` 仅用于原名完整 Core，与 `--public-release-sha256` 不能混用。Agent 需额外应用与组件，Full 仅限私有环境，另需完整缓存、技能及受信运行层和独立摘要。UID 为 0 时不得绕过普通用户装配限制。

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
