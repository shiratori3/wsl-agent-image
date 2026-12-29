# 在 GitHub Actions 构建并私存 Core 种子

[构建指南](../../BUILD.md#锁定系统基线) · [工作流](../../.github/workflows/seed.yml) · [调度与门禁](../../lib/seed_ci.py) · [OCI 格式](../../lib/seed_oci.py) · [传输](../../lib/seed_registry.py)

只维护未初始化的 Linux 系统基线和 Core，不运行 WSL，不制作 Windows 包，不在 Colab 构建系统。日常改应用先用已批准的 Core 走 [archive](../../BUILD.md#受限无特权归档路径)，不必触发 CI。当前源码不能再验收旧 Core 时，才从匹配的系统基线生成新 Core。

## 上线前必须核准

1. **先审材料和运行地点。** 按[许可范围](../../SOURCES.md#预构建制品的试装范围)核实上游许可、通知、对应源码及托管、接收者和保留期。Debian 仅原内部试装；Ubuntu 仅原获准者本人内部试装，不得分发。私有存储不是授权。GitHub 托管构建、私有存储、Google 托管处理和令牌使用须分别获准，否则相应步骤停止。禁止使用个人目录、已登录副本或历史 Full 补料。
2. **先审源码。** 工作流固定 `shiratori3/wsl-agent-image` 的受保护 `main` 当前提交；必须先经授权将本地代码和锁文件纳入该提交。保护工作流、脚本、模板和锁，禁强推、绕过和未经审查的合并。仅 `workflow_dispatch`，不接受 PR、fork、其他分支、旧提交或重新运行。仅用一次性 `ubuntu-24.04` x64 VM，不用 `ubuntu-slim`。`actions/checkout` 固定完整提交且不保留凭据；两个构建容器按摘要固定，联网镜像依据已验构建机 `python:3.13.18-trixie` 的 `RepoDigests`，升级前另行核验上游和本机记录。无运行时下载的 ORAS、Docker 插件或第三方 Python 包。
3. **分环境。** 预建 `seed-build` 和 `seed-publish`，仅允许 `main` 分支部署，不允许同名标签。发布环境设置必需审查者、禁止自审和管理绕过；审批发生在整个发布作业开始前，须复核本次提交、目标、输入和试构建证据。代码还查当前运行的独立审批记录。构建和发布是同一台临时 VM 的不同步骤，不是安全隔离的两台机器；不得运行不可信代码。公开仓日志可见，记录会公开发行版、提交和摘要，不能写入私有文件、凭据或响应正文。没有上传 Actions artifact、共享缓存或自动更新变量的步骤。
4. **首次只试构建可先不接包。** 要复用或发布，另行批准后由管理员用无敏感内容的占位版本预建 `ghcr.io/shiratori3/wsl-agent-image-seeds`，确认 `private`、包数字 ID、所有者、读写名单和整个发布期间的可见性冻结。不要关联或继承公开仓权限，不向公开仓授予包访问权，避免 fork 间接读取。禁止同时改可见性、删包或转移包。REST 检查与注册表写入不是原子操作；若无法管控此窗口，不发布。工具不负责创建包、调整权限或删除版本。
5. **凭据。** 在需要读包的两个环境设置 `SEED_PACKAGE_ID` 变量和 `SEED_READ_TOKEN` 环境密钥；仅在 `seed-publish` 设 `SEED_WRITE_TOKEN`。不得配置同名仓库或组织级密钥兜底。当前个人私有包使用所属账号的独立短期 classic PAT，读仅 `read:packages`，写仅 `write:packages`（可含隐含读权限），不得含 `repo`、删除等权限。个人 PAT 可能访问账号的其他包，不能视作单包凭据，不得转交他人；不接受此风险就停止。工作流自身 `GITHUB_TOKEN` 仅 `contents: read`、`actions: read`。不得将写令牌放到 Colab。

官方依据：[Runner 规格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)、[环境审批](https://docs.github.com/en/rest/actions/workflow-runs#get-the-review-history-for-a-workflow-run)、[包访问控制](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)、[私有个人包元数据](https://docs.github.com/en/rest/packages/packages#get-a-package-for-the-authenticated-user)、[GHCR 权限与认证](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)。

构建工具不随种子分发：[actions/checkout v4.2.2（MIT）](https://github.com/actions/checkout/blob/11bd71901bbe5b1630ceea73d27597364c9af683/LICENSE) 的完整提交见工作流；[Docker 官方 Python 镜像](https://hub.docker.com/_/python)的两个引用与 SHA-256 见[构建脚本](../../lib/reproduce.sh)，Python 及基础系统组件分别适用上游条款。

## 手动触发与复用

在 Actions 的「私有系统基线与 Core」中选 `main`，先选默认 `debian-13`。`ubuntu-24.04` 另起一次，不共享基线或审核。确认 `reviewed` 代表本次材料及操作已获批；不勾选则不执行。

- 首次无记录时明确勾选 `initialize`，保持 `publish=false` 试构建。不会上传；首次试构建结果随 VM 销毁。确认需发布时另发起一次 `publish=true` 的运行，首次仍需 `initialize`。这是新构建，不能把试构建的摘要当作发布摘要。
- 分别维护受控变量 `SEED_DEBIAN_PIN`、`SEED_UBUNTU_PIN`，两个环境使用相同已审批值；限制编辑者，不接收自由输入的包名、标签、地址或构建命令。每份严格 JSON 仅含 `distro`、`recipe`、`revision`、`digest`、`baseline_sha` 五个字段。变量不是密钥，须与独立可信记录核对。缺记录又未明确初始化、格式错误、跨产品、包不可读或校验失败都应停止，不删记录强制重建。
- `recipe` 是把[规范基线清单](../../lib/baseline.py)的 `archive_sha256` 固定为 64 个零后的 SHA-256，绑定目标、系统锁、基础归档、装配镜像、Docker 公钥和既定系统配方文件。已批准记录与当前配方相同就按 OCI 摘要取回原始两文件，用 `--verify-baseline` 核验，不重复系统构建；`initialize` 不覆盖有效记录。配方变化才重新执行 `--build-baseline`。两条路径均用 `--profile core --baseline … --baseline-sha256 … --reproduce …` 并复查系统锁和未初始化状态。只改应用而未触及系统配方不会使系统锁失效。
- 预检要求本机 Linux amd64 Docker、工作区至少 12 GiB 空闲和全新检出；实际峰值另看 Docker 数据盘、缓存与展开空间。脚本在断网容器中先测 `unshare`、挂载和 `mknod`，需要 `SYS_ADMIN`、`MKNOD` 和相应 seccomp、AppArmor 策略。还要能访问锁定容器、发行版归档、软件源及 Core 输入。不要为通过测试关闭宿主保护。托管机标称资源和预装 Docker 不保证预检通过。

发布步骤只发送 OCI 空配置 `{}` 和原始 `baseline.json`、`system.tar.gz`、同产品 Core `.tar.gz`，不使用 `docker export`，不发送交付目录或缓存。每次写前核对私有包，按摘要回读清单；中途失败可能已留下 blob 或版本，先人工查明，勿视作已批准或自动重试。

**独立交接**：审核者核对受保护提交、运行 ID、审批人、包 ID、系统配方、生成/复用及验收结果，将发布输出的六字段记录（上述五字段加 `core_sha`）连同包 ID 和运行出处放入另行受控的签核记录，再人工更新五字段变量。`revision` 是生成这份 OCI 制品的 40 位源码提交；`digest` 是 `sha256:` 加 64 位小写十六进制 OCI 清单摘要，`baseline_sha` 是 `baseline.json` 摘要，清单再绑定 `system.tar.gz`；`core_sha` 是原始 Core 文件摘要。三者不能互换。OCI 注解和同目录哈希不是签名或可信来源，不能从可变标签、同一下载目录或日志自动建立信任。

## Debian 原生隔离能力预检

这是独立的[手动工作流](../../.github/workflows/native-probe.yml)，**默认关闭，只测试合成输入，不生成基线**。原有 `seed.yml` 仍走 Docker，失败不自动切换。原 Docker 试构建在设置根挂载递归私有传播时收到 `EACCES`；这不是具体安全策略的审计结论，也不说明原生 VM 一定允许相同操作。

[GitHub 托管 Runner 说明](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges)允许标准 Linux VM 使用免密 `sudo`，但不保证每种内核操作可用。仅按[服务条款](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions)测试本仓所需能力，不适用于 `ubuntu-slim`、自托管机或开发者本机。不要在本机执行探针或提权命令。离线验证仅运行 `python3 -IB -m unittest discover -s tests -p 'test_native_probe*.py'`，系统调用和启动链均使用替身。

1. 先审本次受保护 `main` 的工作流、[普通用户入口](../../lib/native_probe.py)、复用的 [Git 与 API 核验](../../lib/seed_ci.py)和[固定探针](../../lib/native_probe_inner.py)。修改探针须重新审查代码和 `sha256sum lib/native_probe_inner.py`，再更新入口的 `INNER_SHA256`。摘要防止误换，不能代替对同一提交的审核。
2. 另获一次授权后，仅在官方仓库对新提交手动派发 `native-probe.yml`，选 `main`，同时勾选 `probe_debian13` 和 `reviewed`。不要触发 `seed.yml`。复用仅允许 main 的 `seed-build`，只读 `contents`，不用 GHCR、缓存、制品上传或发布环境。不勾选会跳过，跳过不算通过；不重跑旧任务。
3. 入口核对托管 Ubuntu 24.04 x64、首次运行、干净检出、固定探针摘要和受保护分支的当前 SHA。只将已核验的 Git 对象字节经标准输入传递，不让提权后的解释器打开工作区脚本。固定 `sudo -n` 后再次清空环境，清除附加组、继承和环境能力，仅保留 `SYS_ADMIN`、`MKNOD` 并设置 `no_new_privs`。用系统自带的 [setpriv](https://manpages.ubuntu.com/manpages/noble/en/man1/setpriv.1.html) 和 [unshare](https://manpages.ubuntu.com/manpages/noble/en/man1/unshare.1.html) 建立私有挂载、PID、IPC、网络命名空间和独立 proc；不修改宿主策略。
4. 只在私有临时文件系统中模拟 `proc`、`tmpfs`、独立 `devpts`、设备节点和输入绑定只读重挂，检查网络隔离并逆序卸载。成功必须同时有固定成功回执、零退出码、空错误流和父挂载视图一致。保留运行链接、提交、脱敏结论和零制品证据。权限拒绝、信号、超时、清理不确定、输出异常或验证不全均停止，不能关闭防护、增加权限或改用另一条路径继续。

**通过也不是构建许可。** 探针仍在 VM 初始用户命名空间中持有高权限，能看到宿主文件系统；新网络命名空间不能隔离文件路径形式的 Unix 套接字。这里没有运行外部包、安装脚本、APT 或 chroot，也未验证可信 RootFS 和工具链。将来若要原生构建，须先另审固定工具和输入摘要、只读输入与独立可写区、宿主文件及套接字不可达、代码执行权限和产物验收，另定配方身份，不能直接在 Runner 上运行现有系统安装脚本或复用 Docker 基线身份。

## Colab 仅拉取 Core

仅在获准的私有、无其他使用者的运行时使用。先自行准备已验的完整源码（包括锁文件），在源码根目录执行；独立核对将执行的代码与启动解释器，不从 GHCR 下载工具或执行归档内容。以下为可直接粘贴的 Python 单元。输入来自独立签核记录；令牌使用本次专用只读 PAT，隐藏输入经管道交给隔离子进程，不写参数、磁盘、环境变量或单元源码。不要在共享笔记本、调试器、会记录输入的终端或含未知扩展的会话输入。托管运行时仍可接触明文；用后撤销专用令牌并按约定销毁运行时。

```python
import getpass, os, pathlib, subprocess, sys, tempfile, warnings

root = pathlib.Path.cwd().resolve()
if not (root / "pull_seed.py").is_file() or sys.version_info < (3, 11):
    raise RuntimeError("请进入可信源码根目录，使用 Python 3.11+")
tmp = root / ".tmp"
tmp.mkdir(mode=0o700, exist_ok=True)
if tmp.is_symlink() or tmp.stat().st_uid != os.getuid() or tmp.stat().st_mode & 0o022:
    raise RuntimeError("请使用本人所有且其他人不可写的本地暂存区")
work = pathlib.Path(tempfile.mkdtemp(dir=tmp, prefix="colab-seed."))
distro = input("发行版（默认为 debian-13）：").strip() or "debian-13"
name = {"debian-13": "debian13-agent.tar.gz", "ubuntu-24.04": "ubuntu2404-agent.tar.gz"}[distro]
pkg = input("私有包数字 ID：").strip()
revision = input("已审来源提交：").strip()
digest = input("OCI sha256:…：").strip()
base_sha = input("baseline.json SHA-256：").strip()
core_sha = input("Core SHA-256：").strip()
cmd = [sys.executable, "-IB", "pull_seed.py", "--token-stdin", "--package-id", pkg,
       "--distro", distro, "--revision", revision, "--digest", digest,
       "--baseline-sha256", base_sha, "--seed-sha256", core_sha, "--output", str(work / "seed")]
with warnings.catch_warnings():
    warnings.simplefilter("error", getpass.GetPassWarning)
    subprocess.run(cmd, input=getpass.getpass("仅 read:packages 的专用令牌：").encode("ascii"),
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, check=True)
seed = work / "seed" / name
print("已验 Core：", seed, "当前 UID：", os.getuid())
```

普通终端可直接用 `python3 -IB pull_seed.py --help` 查看参数；去掉 `--token-stdin` 即隐藏输入。工具只接受固定私有包、固定清单摘要和独立文件摘要，仅允许到指定 GitHub CDN 的无认证下载重定向。输出父目录须本人所有且 `0700`，子目录不得存在或经链接。只下载 Core，不解包；核验源码绑定、系统锁和未初始化状态后才发布本地文件。使用本地磁盘，不要直接在 Drive/FUSE 上读写装配目录。检查容量，包括私有快照、应用输入、临时展开和最终产物。

**下一单元只在同一普通用户环境运行**。若 Colab 的 UID 为 0，拉取不代表可以装配；不要放宽检查或伪造身份。请改用获批的非 root 环境，从独立记录重新核验该用户可读的私有副本。以下以 Agent 为例，缓存须另行合规准备，包含对应 `apps/`、`components/`。Full 另需 `skills/`、[已验运行层和独立摘要](../../BUILD.md#full-共享运行层)，不能从旧 Full 反抽。消费运行层不要求在 Colab 生成运行层。

```python
if os.getuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid():
    raise RuntimeError("archive 要求真实、有效身份一致的普通账号")
cache = tmp / (name.removesuffix(".tar.gz") + "-reproduce")
subprocess.run([sys.executable, "-IB", "image.py", "archive", "--distro", distro,
                "--profile", "agent", "--seed", str(seed), "--seed-sha256", core_sha,
                "--cache", str(cache), "--output", str(work / "agent")], check=True)
subprocess.run([sys.executable, "-IB", "image.py", "verify", "--distro", distro,
                "--profile", "agent", str(work / "agent/files" / name)], check=True)
```

两个单元都不自动上传、挂载 Drive、申请权限或安装软件。需要系统 CA、Git 和 GNU 工具；域名、配额、可用空间、会话寿命、UID、文件系统及内核能力须现场确认。静态校验不是 WSL 导入、首次改密、动态导航或服务实测。离线回归：`python3 -B -m unittest discover -s tests -p 'test_seed*.py'`。
