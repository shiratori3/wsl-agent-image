# 用公开瘦种子装配 Debian 13 WSL 镜像

[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/shiratori3/wsl-agent-image/blob/main/notebooks/build-debian-wsl.ipynb) · [查看 Notebook 源码](../../notebooks/build-debian-wsl.ipynb)

使用新的独占标准 CPU 运行时，不预挂载 Drive、不提供 Secrets。确认信任本仓库 `main` 后检查表单并选择「全部运行」。Notebook 以 UID 1001 在独立目录匿名克隆并打印实际源码提交，默认生成 Agent 10 件基础包。勾选 `INCLUDE_WINDOWS_ASSETS` 后按清单下载并校验五件附件，生成 15 件完整包。建议保持 `VERIFY_OUTPUT` 开启。Full 预检失败时先看[隔离限制](#full-从空缓存生成)，不会自动跳过 Landlock。

默认通过浏览器下载 ZIP 和 `SHA256SUMS`。超过 1 GiB 推荐选择 `drive`：构建完成后才请求挂载并写入「我的云端硬盘」下的新目录。单独保存单元格显示的摘要，下载后在 Windows 用 `Get-FileHash` 核对。传输失败可改选输出方式，只重跑表单和保存单元；不要在已挂载 Drive 的运行时重新构建。取回文件后断开并删除运行时。

无需 Docker 或 GitHub 个人访问令牌（PAT），即可从公开瘦种子装配 Debian 13。本文匿名拉取仅适用于 Debian 13；Ubuntu 24.04 不提供公开种子，仅本人可使用[本地种子](../../BUILD.md#ubuntu-本地瘦种子)或[私有 GHCR](SEEDS.md#colab-仅拉取-core)。

当前登记摘要：`RELEASE_SHA=8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf`

[对应源码 Release](https://github.com/shiratori3/wsl-agent-image/releases/tag/debian13-sources-4ec0643d6432)（装配无需下载） · [审核记录](audit/debian-core-b86471a.json) · [登记表](../../lib/public_seed.py)

该种子按不可变登记、审核记录及归档内部契约验收，不依赖当前源码复算旧配方。当前源码使用更新的 Full 插件；生成新运行层时须独立保存本次摘要，不得使用旧运行层摘要。

## 匿名拉取

在 Linux x86-64 或 WSL2 上准备 Python 3.11+、Git、系统 CA 和 GNU 命令行工具。用普通账号进入包含 `scripts/prefetch_public.py` 的可信源码根目录，从独立渠道核对登记摘要后，**任选下面一段 Bash 整块运行**。

两段都会从 `ghcr.io/shiratori3/wsl-agent-image-core-public` 匿名拉取种子并联网预取应用，再离线装配和校验。最后打印的 `.tar.gz` 才是可导入 WSL 的镜像。

## 补齐缓存并离线装配

### Core 和 Agent（含 Colab）

- **Colab**：使用独占 CPU 运行时和本地磁盘，不挂载 Drive，不传入 Secrets。Colab 默认以 `root` 启动，运行脚本前先切换到普通账号。将整段放入同一个 `%%bash` 单元，停机前下载成品。
- **Agent**：把 `PROFILE=core` 改成 `PROFILE=agent`，即可加入 OpenCode、RTK 和 Codex 选装材料。
- **已有缓存**：将 `CACHE` 指向已有 Debian 13 专用缓存，跳过 `mkdir -m 700`。原件齐全时还可跳过不带 `--check-only` 的预取命令。

```bash
set -euo pipefail
umask 077
PROFILE=core
RELEASE_SHA=8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf
mkdir -p "$PWD/.tmp"
WORK=$(mktemp -d "$PWD/.tmp/public-assembly.XXXXXXXX")
CACHE="$WORK/cache"
mkdir -m 700 "$CACHE"
python3 -IBS scripts/pull_public_core.py --release-sha256 "$RELEASE_SHA" --output "$WORK/verified"
python3 -IBS scripts/prefetch_public.py --profile "$PROFILE" --cache "$CACHE"
python3 -IBS scripts/prefetch_public.py --profile "$PROFILE" --cache "$CACHE" --check-only
python3 -IBS image.py archive --distro debian-13 --profile "$PROFILE" \
  --seed "$WORK/verified/debian13-public-seed.tar.gz" \
  --public-release-sha256 "$RELEASE_SHA" --cache "$CACHE" --output "$WORK/$PROFILE"
ARCHIVE="$WORK/$PROFILE/files/debian13-agent.tar.gz"
python3 -IB image.py verify --distro debian-13 --profile "$PROFILE" "$ARCHIVE"
printf '镜像：%s\n' "$ARCHIVE"
```

### Full 从空缓存生成

**Full 仅限本人自用，请勿对外分发成品。** 默认强制 Landlock ABI ≥ 6（上游 Linux 6.12 起），失败即停止，不自动回退；WSL2 也须确认实际可用。还需 Debian 系 glibc 库路径和 `libseccomp.so.2`。

仅在独占 Colab 等**无敏感数据的临时隔离环境**才可显式使用 `--allow-no-landlock`。用普通账号和本地磁盘，不挂载 Drive，不传入 Secrets。该参数会直接跳过 Landlock，即使内核支持它：构建进程可以读写该账号有权访问的其他文件，也不再受 Landlock 的执行白名单和跨域信号限制。seccomp 仍强制启用，不能视为等同于完整隔离。取回成品后销毁运行时。

旧配方运行层须按当前源码在新目录重新生成，不得重签或复用旧目录。

无需先装配 Core。下面直接从本次构建日志取得运行层摘要，不从待验目录推算；请单独保存该摘要。

```bash
set -euo pipefail
umask 077
RELEASE_SHA=8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf
mkdir -p "$PWD/.tmp"
WORK=$(mktemp -d "$PWD/.tmp/public-full.XXXXXXXX")
CACHE="$WORK/cache"
mkdir -m 700 "$CACHE"
python3 -IBS scripts/pull_public_core.py --release-sha256 "$RELEASE_SHA" --output "$WORK/verified"
python3 -IBS scripts/prefetch_public.py --profile full --cache "$CACHE"
python3 -IBS scripts/prefetch_public.py --profile full --cache "$CACHE" --check-only
python3 -IBS image.py build-runtime --cache "$CACHE" --output "$WORK/runtime" | tee "$WORK/build.log"
RUNTIME_SHA256=$(sed -n 's/^RUNTIME_SHA256=//p' "$WORK/build.log")
[[ $RUNTIME_SHA256 =~ ^[0-9a-f]{64}$ ]]
python3 -IBS image.py verify-runtime --runtime "$WORK/runtime" --runtime-sha256 "$RUNTIME_SHA256"
python3 -IBS image.py archive --distro debian-13 --profile full \
  --seed "$WORK/verified/debian13-public-seed.tar.gz" \
  --public-release-sha256 "$RELEASE_SHA" --cache "$CACHE" \
  --runtime "$WORK/runtime" --runtime-sha256 "$RUNTIME_SHA256" --output "$WORK/full"
ARCHIVE="$WORK/full/files/debian13-agent.tar.gz"
python3 -IB image.py verify --distro debian-13 --profile full "$ARCHIVE"
(cd "$WORK/full" && sha256sum -c files/SHA256SUMS.txt)
printf '镜像：%s\n' "$ARCHIVE"
```

如满足上述例外条件，请在运行整段脚本**之前**将 `build-runtime` 一行替换为下行，其他步骤不变。默认构建失败会结束当前 Bash 单元。新单元中仍须用普通账号进入可信源码根目录，重新执行 `set -euo pipefail` 和 `umask 077`，恢复 `WORK`、`CACHE`、`RELEASE_SHA` 等变量，确认输出子目录不存在，再从构建步骤继续。也可用新目录重跑整段。

```bash
python3 -IBS image.py build-runtime --cache "$CACHE" --output "$WORK/runtime" --allow-no-landlock | tee "$WORK/build.log"
```

## 实测记录与已知限制

- **Core · Colab**（`4d88c38`）：旧预取入口约 5 分钟完成。与本机清单相比，28,562 项中 28,558 项一致；严格比较仍有 7 处路径差异（Git pack 相关路径 6 处、应用 `SHA256SUMS` 1 处）；未取回云端校验表原件，不能断言其差异的原因。
- **Agent · Colab**（`551e7f7`）：免 PAT 从空缓存预取 30 件原件，无 Docker 装配并通过归档和文件清单校验，共约 6 分 15 秒。
- **Full · Colab**（`b81d712`）：约 93 秒预取全部 946 件原件并裁剪 28 项技能，只读复验通过。容器查询 Landlock 时返回 `ENOSYS`，未生成运行层。
- **Full · Colab**（`e95c170`，2027-01-01）：公开种子和空缓存 946 件原件通过核验；Landlock 返回 `ENOSYS`，默认构建退出 1，显式例外后生成并校验运行层，无 Docker 装配 Debian Full，归档、校验表和静态检查通过。未进行 WSL 启动或跨端清单比较。
- **Full · 本机 WSL2**：在 Landlock ABI 7 下完成无 Docker 装配。临时副本验证了 OpenCode 2.6.7、多副本端口避让和五款预装插件默认关闭、按需启用。

维护者请看[投影、发布、缓存校验与跨端比较](PUBLIC-CORE-MAINTAINER.md)。
