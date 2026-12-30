# mkosi 离线工程：Debian 13 先行

这是独立的试验入口，不替换 `build.sh`、Docker、[种子工作流](SEEDS.md)或两种产品的正式归档。普通用户可以制备、复核工程和验收候选；**宿主入口不会启动 mkosi、客体或 APT**。真实构建需要单独授权。当前仅做过离线制备和模拟交接，未通过真实客体验收。

**Debian 基线先走独立 KVM 试点**。该路径由只读介质提供 v26 和工程，不要求客体预装 mkosi。下文 `/usr/bin/mkosi`、`/mnt/job` 是另备受审客体时的通用接口，不要与试点的路径混用。GitHub 标准托管 VM 和 TCG 都不是本项目的安全构建后端。

## 两个产品共用一条路线

采用官方 [systemd/mkosi v26](https://github.com/systemd/mkosi/releases/tag/v26)，限定提交 [`84af20892b61c8e177e391f997ded8b4cb5514f2`](https://github.com/systemd/mkosi/tree/84af20892b61c8e177e391f997ded8b4cb5514f2)，不是滚动版本、发行版同名包或第三方 Action。上游源码按其 [许可](https://github.com/systemd/mkosi/tree/84af20892b61c8e177e391f997ded8b4cb5514f2/LICENSES) 使用，不打入 RootFS。维护者须独立核对签名标签、提交、工具及客体镜像摘要；`MinimumVersion=26` 只设下限，不验证安装来源。

这里要在官方 WSL 树上安装锁定增量，并在第二阶段复用未初始化系统树，而不是从仓库重新引导一个近似发行版。因此选择 [BaseTrees](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/resources/man/mkosi.1.md#L850-L864)，不改为 mmdebstrap 重新引导。只有需要从零创建最小系统、或 mkosi 无法保留某产品必需的元数据且替代方案已独立证明可行，才另审不同后端；换工具本身不能解决宿主隔离。

- [Debian 适配器](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/distribution/debian.py#L20-L75)用 APT。本仓固定 `debian-13`、`trixie`、`x86-64`（dpkg `amd64`）、官方 WSL v1.26.0.0 和 `lib/system.lock`，不使用上游默认发行版。裁减后的锁有 256 行、124 件 deb，其余由基础树提供；另需 Docker APT 公钥。`libatomic1` 保留并标为 manual，安装后须核对全部版本、架构和两类 APT 标记。
- [Ubuntu 适配器](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/distribution/ubuntu.py#L17-L56)继承 Debian 适配器。计划共用入口，指定 `ubuntu`、`noble`、[独立归档、锁与产品模板](../../lib/targets.py)，另验 Ubuntu keyring、[Noble 工具和许可](../../lib/noble_tools.py)、浏览器及 Snap 过渡包的缺席、账号与服务。不能复用 Debian 公共目录里的同名包或基线。`--distro ubuntu-24.04` 目前在读取缓存前拒绝；既有 Ubuntu Docker 测试不代表 mkosi 已通过。

## 普通用户制备

使用已审、无并发写入的独立检出，Linux x86_64、Python 3.11+（带 `os.memfd_create` 和 `fcntl` 封印）、支持 `MFD_NOEXEC_SEAL` 的内核、独占私有父目录和[已审核缓存](SEEDS.md#debian-原生离线选材)。每阶段原件上限 1 GiB。无网络、无下载、无宿主安装。工作包包含第三方原件，只能在已批准范围内使用，不要上传。

```bash
work=$(mktemp -d "$PWD/.tmp/mkosi.XXXXXXXX")
tool=(/usr/bin/python3 -IBS lib/mkosi_build.py --distro debian-13)
"${tool[@]}" baseline --output "$work/system-job"
# 维护者核对工程和受控记录，不从待验目录反算信任值。
"${tool[@]}" check --job "$work/system-job" --job-sha256 "$SYSTEM_JOB_SHA"
```

[入口](../../lib/mkosi_build.py)核对锁和匿名封印快照，将官方 gzip 归档**原字节**命名为 `base.tar.gz`。v26 [按后缀识别 tar](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/archive.py#L60-L61)，直接交 `.wsl` 可能变成[普通文件复制](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L1179-L1207)。工程仅含 `mkosi.conf`、`base.tar.gz`、`finalize.chroot`、`payload/` 和 `mkosi-job.json`。最后一项记录后端提交、配置、阶段、源码、原件和投递文件摘要；工作包 SHA-256 指该清单原始字节。`check` 对照独立摘要、当前源码和整棵目录，拒绝新增自动发现配置、链接和权限漂移。

## 仅在批准的临时客体中实测

[托管案例](SEEDS.md#公开案例的适用范围)不能证明允许在本仓修改 AppArmor。上游[明确声明不是安全边界](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/resources/man/mkosi-sandbox.1.md#L20-L22)。其 [proc 来自外层](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/sandbox.py#L813-L820)，[断网还取决于能力](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/sandbox.py#L1172-L1178)。保留原三个 chroot 守卫意味着目标必须看得见与自身不同的客体 PID 1 根。**不能在带 Actions 控制面、令牌和管理套接字的 Runner 上直接以 root 运行。** 不继续扩展合成探针。

每阶段使用全新、无网卡、无凭据、无宿主共享及设备直通的专用客体。没有获准的虚拟化能力时，托管 Runner 路径到此停止；可改用独立离线测试 VM，不绕过平台限制。外部限制内存、磁盘和时间。只用已审的固定客体镜像，内含 v26、Python、GNU tar、gzip、systemd 工具、APT 和 Debian archive keyring（即使不装包，[上游初始化仍检查 keyring](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/installer/apt.py#L136-L148)）。`ToolsTree=no` 使用这份客体工具，不自动引导工具树。客体内不得有其他 mkosi 配置、代理或用户 dotfiles。

将刚核验的工程以保留目录、属主与执行位的**只读、可执行**介质提供在客体 `/mnt/job`，只将 `payload:job` 绑定到 `/work/src/job`。工作区、缓存和输出在客体独占空白盘。下列命令仅为另获授权后的客体 root 测试步骤，**不在开发机或 Runner 宿主执行**：

```bash
set -eu
test "$(id -u)" = 0
mkdir -m 0700 /var/tmp/wsl-mkosi
mkdir -m 0700 /var/tmp/wsl-mkosi/{work,cache,packages,out}
m() { env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 /usr/bin/mkosi "$@"; }
test "$(m --version)" = 'mkosi 26'
m --directory=/mnt/job summary
# 先核对解析结果：仅一个输入树、一个 finalize、无额外包或脚本，输出为 tar.gz。
m --directory=/mnt/job build
```

`CacheOnly=always` 配合空的新缓存[跳过同步](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L4820-L4844)；有基础树且[没有 Packages 时不重新安装发行版](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L257-L265)。不用会[打开网络的 PrepareScripts](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L795-L866)。[FinalizeScripts](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L1024-L1095) 遵循 `WithNetwork=no`。本仓[目标内脚本](../../lib/mkosi-finalize.chroot)检查只读挂载和客体身份，重建私有 `/tmp` 布局，以空解析配置及白名单环境调用原 `base.sh --chroot baseline` 或 `restore`，不跳过原守卫。`baseline` 在创建 agent 前结束；`restore` 不接收系统包，不运行系统安装，并再次禁用可能被上游 preset 启用的 Docker 服务。

## 导出、验收与复用

关机后仅由独立受信通道取出 `/var/tmp/wsl-mkosi/out/baseline.tar.gz` 或 `core.tar.gz` 的普通文件字节，最大 4 GiB，不跟随输出链接、不挂入宿主工作区、不直接发布。独立 KVM 基线试点改用 `receive` 处理小于 2 GiB 的裸字节，不再重复执行 `accept`。维护者记录受审源码、客体镜像摘要、实际 v26 工具、工作包摘要、操作结果、归档摘要及清理证据。`--runtime-sha256` 是外部核准的客体镜像摘要，**程序只记录此声明，不证明客体身份或运行出处**。

```bash
"${tool[@]}" accept --job "$work/system-job" --job-sha256 "$SYSTEM_JOB_SHA" \
  --runtime-sha256 "$VM_SHA" --archive "$work/baseline.tar.gz" --archive-sha256 "$SYSTEM_ARCHIVE_SHA" \
  --output "$work/system-result"
# 独立取得原件后离线审计；输出是待审证据，不是批准。
/usr/bin/python3 -IBS lib/mkosi_git.py "$BUNDLE_DIR"
# 核准 mkosi-result.json 及两个 bundle 的独立字节摘要后才能制备 Core。
"${tool[@]}" core --baseline "$work/system-result" --baseline-sha256 "$SYSTEM_RESULT_SHA" \
  --bundle-source "$BUNDLE_DIR" --zinit-sha256 "$ZINIT_SHA" --p10k-sha256 "$P10K_SHA" --output "$work/core-job"
"${tool[@]}" check --job "$work/core-job" --job-sha256 "$CORE_JOB_SHA"
# 在第二台全新客体重复上述实测、关机导出和签核。
"${tool[@]}" accept --job "$work/core-job" --job-sha256 "$CORE_JOB_SHA" \
  --runtime-sha256 "$VM_SHA" --archive "$work/core.tar.gz" --archive-sha256 "$CORE_ARCHIVE_SHA" \
  --output "$work/core-result"
```

系统层复用须重新检查独立清单摘要、当前 mkosi 配方及归档，调用 [baseline 检查](../../lib/baseline.py)核对锁、系统身份和未初始化状态。[Core 输入](../../lib/mkosi_core.py)另核对 21 件原件和两个 Git bundle，复用离线 Git 引用、对象和提交核查、许可与 chezmoi 准备；最终调用 [Core 锁定验收](../../image.py)。同目录自报哈希、提交号和旧 Docker 归档不能替代独立证明。候选仅含 `mkosi-result.json` 和阶段归档，不是 Docker `baseline.json`，不能用于 `SEED_DEBIAN_PIN`、OCI 或正式交付。

Core 工作包内嵌已核准的系统层清单。`check` 会重算父清单摘要、复核系统配方并比对 `base.tar.gz`，但无法从重打包后的 Git 文件反推出原始 bundle。**签核必须覆盖制备过程和完整工作包**，包括独立原件摘要、Git 核查、生成的文件及其摘要；不能仅凭 `check` 返回成功建立信任。

### 两份独立 Git 原件

- zinit：[固定提交](https://api.github.com/repos/zdharma-continuum/zinit/git/commits/8682ebe560c5c88c0f30e266fc4a6770b06bba77) 的 GitHub 验证状态为 `valid`，核对[根树、入口和许可](https://api.github.com/repos/zdharma-continuum/zinit/git/trees/b5921c4ac46d478c72b4a44865896d0b1b855ac4)。
- powerlevel10k：[提交](https://api.github.com/repos/romkatv/powerlevel10k/git/commits/35833ea15f14b71dbcebc7e54c104d8d56ca5268)未签名，指向该提交的 [v1.20.0 注释标签](https://api.github.com/repos/romkatv/powerlevel10k/git/tags/ff0311157d6b24fea21aa70699783f362b0f554f)验证状态为 `valid`，核对[根树、入口和许可](https://api.github.com/repos/romkatv/powerlevel10k/git/trees/4da9abfb263670c24dc63e6b9de0dbdf7dc95c9a)。

公开 API 不能代替本地独立验签。另获批准后，由维护者在隔离的取材环境从上述原仓取完整历史，按独立确认的签名者和信任根分别执行 `git verify-commit`、`git verify-tag`，核对提交、标签指向及文件。不要从旧缓存导出。仅在一次性裸仓中建立 `refs/heads/image-pin` 指向所审提交，以 `git bundle create --version=2 "$BUNDLE_DIR/$commit.bundle" refs/heads/image-pin` 生成实际交接字节，不带前置历史或额外引用。两个同提交的包不保证字节相同。

`BUNDLE_DIR` 是复现缓存外的私有目录，只含两份 `<40 位提交>.bundle`，单个至多 128 MiB。用受审 Git 和 `prlimit` 在受限磁盘及断网环境运行[审计](../../lib/mkosi_git.py)，不检出、不加载钩子；要求单引用、完整可达对象、根树和入口匹配。维护者另存来源、签名者、生成环境和 **这两份文件** 的 SHA-256。`approved: false` 不可自动转为签核结果。Core 仅从该目录和 21 件锁定缓存原件制备，封印复算后在私有副本上再次检查 Git，再重打包；拒绝缓存回退，不写回。

### 保真要求

v26 [普通用户导出会压平属主，解包也未指定 `--xattrs-include=*`](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/archive.py#L25-L95)。当前拒绝单一属主或组的候选，以及带 PAX 扩展属性记录的官方 WSL 或系统基线；不删除属性强行通过。候选无记录不能证明先前没有丢失。真实放行前还须独立比较数值 UID/GID、硬链接、ACL、能力、特殊权限、服务和首次改密状态，核对 [mkosi 自动处理](https://github.com/systemd/mkosi/blob/84af20892b61c8e177e391f997ded8b4cb5514f2/mkosi/__init__.py#L4000-L4044)引起的额外变化。不能证明无损则停止，另审客体内保真展开、目录基础树与独立导出。任何失败均销毁专用客体，保留脱敏记录，不改锁、不开放网络、不降低宿主保护。
