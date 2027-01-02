# 私存完整 Core 种子：本机上传与远程复现

[构建指南](../../BUILD.md#锁定系统基线) · [工作流](../../.github/workflows/seed.yml) · [调度与门禁](../../lib/seed_ci.py) · [OCI 格式](../../lib/seed_oci.py) · [传输](../../lib/seed_registry.py)

只维护未初始化的 Linux 系统基线和 Core，不运行 WSL，不制作 Windows 包，不在 Colab 构建系统。日常改应用先用已批准的 Core 走 [archive](../../BUILD.md#受限无特权归档路径)，不必触发 CI。当前源码不能再验收旧 Core 时，才从匹配的系统基线生成新 Core。

**默认仍为 Docker。** [mkosi 离线工程](MKOSI.md)是独立、手动、默认关闭的 Debian 试验路径，不触发工作流。下述 Docker 种子格式、发布和 Colab 步骤均不接收 mkosi 候选。

**个人维护者可直接从本机上传，不需要 GitHub Actions 或第二人审批。** 只有选用下方可选 CI 时才需要受保护分支和独立审批。私有包存放的是完整 Core，不是 [Debian 公开瘦种子](PUBLIC-CORE.md)或 [Ubuntu 本地瘦种子](../../BUILD.md#ubuntu-本地瘦种子)。Ubuntu 仅限本人使用，不开放匿名拉取；私有存储也不自动获得第三方托管和再分发许可。

## 种子生命周期

按产品分别记录审批状态。`main` 只通过独立保存的不可变发布清单和版本化格式契约消费已发布 Core，不用当前构建源码逆推旧配方。历史构建源码复算由对应 Git Tag 承担，不在主分支叠加摘要逆转补丁。公开种子采用[同一分级](PUBLIC-CORE-MAINTAINER.md#种子生命周期)，不共用凭据或签核。

- **Current**：完整支持拉取、装配及新构建。
- **Previous**：保留消费兼容和必要修复，不改写旧回执。
- **Archived**：确认对应 Git Tag 与签核提交相符，保存不可变发布清单后，改在该标签上独立复现。
- **Retired**：停止主分支兼容，不再承诺历史复现。

私有审批记录由维护者保管，只有前两档可交给当前拉取工具；离线工具无法获知外部撤销。核对固定仓库、私有包名、数字 ID 和可见性，按批准的 OCI 摘要核对三层结构、大小、摘要、发布来源与目标。Core 还必须符合发行版标记、系统锁、未初始化状态、必要文件及能力属性要求。不要用同次下载返回的注解替代独立回执。CI 复用系统基线和新发布仍须严格匹配当前构建配方。

## 个人本机上传

先确认 `ghcr.io/shiratori3/wsl-agent-image-seeds` 属于本人且为 `private`。首次可用不含系统数据的占位版本创建包，确认私有属性和数字 ID 后再上传真实材料。不要继承公开仓权限，传输期间不要变更归属或可见性。两个发行版分别构建和记录摘要，不能混用。

从可信干净的源码提交按[锁定系统基线](../../BUILD.md#锁定系统基线)生成基线并恢复构建 `--profile core`。`BASELINE` 是本次基线目录，`CORE` 是同批未初始化的原名归档，两个摘要分别取自可信构建记录。上传入口核对 HEAD，不证明构建出处。

```bash
set -o pipefail
gh auth token --hostname github.com --user shiratori3 |
  python3 -IB scripts/push_seed.py --token-stdin --package-id "$PACKAGE_ID" \
    --distro "$DISTRO" --revision "$(git rev-parse HEAD)" \
    --baseline "$BASELINE" --baseline-sha256 "$BASELINE_SHA" \
    --core "$CORE" --seed-sha256 "$CORE_SHA"
```

仅将令牌送入管道，不要单独执行管道左侧、开启命令跟踪或记录输入。也可省略管道和 `--token-stdin`，按提示隐藏输入。上传需 `write:packages`，读取需 `read:packages` 或 `write:packages`，其他已有权限不影响使用。服务端未声明 scope 时仍检查包身份、私有属性和实际操作权限，不保证所有令牌类型都能访问 GHCR。

保存成功回读后的完整 JSON 回执。拉取时除 `package_id`、`revision`、`digest`、`baseline_sha`、`core_sha` 外，须传 `--publisher local`、`--recipe-sha256`（回执的 `recipe`）和 `--system-sha256`（`system_sha`）。已有本机回执包含这些字段，无需重传。`local` 不表示经过 Actions，不能用作 CI 基线记录。工作流签核记录使用 `--publisher workflow` 和 `--recipe-sha256`，不传 `--system-sha256`。上传中断先核对远端版本，不能假定没有写入。

两产品三档按锁装配 Lightpanda 1.0.11（AGPL-3.0），但它不进入公开种子；该无头 CDP/Playwright 浏览器存在兼容性限制，不是图形浏览器，尚未实测。Windows Chrome 和 F12 仍用于图形调试。

## 上线前必须核准

以下是可选的 Actions 构建与发布流程，不是本机上传的前置条件。

1. **先审材料和运行地点。** 按[许可范围](../../SOURCES.md#预构建制品的试装范围)核实上游许可、通知、对应源码及托管、接收者和保留期。Debian 仅原内部试装；Ubuntu 仅原获准者本人内部试装，不得分发。私有存储不是授权。GitHub 托管构建、私有存储、Google 托管处理和令牌使用须分别获准，否则相应步骤停止。禁止使用个人目录、已登录副本或历史 Full 补料。
2. **先审源码。** 工作流固定 `shiratori3/wsl-agent-image` 的受保护 `main` 当前提交；必须先经授权将本地代码和锁文件纳入该提交。保护工作流、脚本、模板和锁，禁强推、绕过和未经审查的合并。仅 `workflow_dispatch`，不接受 PR、fork、其他分支、旧提交或重新运行。仅用一次性 `ubuntu-24.04` x64 VM，不用 `ubuntu-slim`。`actions/checkout` 固定完整提交且不保留凭据；两个构建容器按摘要固定，联网镜像依据已验构建机 `python:3.13.18-trixie` 的 `RepoDigests`，升级前另行核验上游和本机记录。无运行时下载的 ORAS、Docker 插件或第三方 Python 包。
3. **分环境。** 预建 `seed-build` 和 `seed-publish`，仅允许 `main` 分支部署，不允许同名标签。发布环境设置必需审查者、禁止自审和管理绕过；审批发生在整个发布作业开始前，须复核本次提交、目标、输入和试构建证据。代码还查当前运行的独立审批记录。构建和发布是同一台临时 VM 的不同步骤，不是安全隔离的两台机器；不得运行不可信代码。公开仓日志可见，记录会公开发行版、提交和摘要，不能写入私有文件、凭据或响应正文。没有上传 Actions artifact、共享缓存或自动更新变量的步骤。
4. **首次只试构建可先不接包。** 要复用或发布，另行批准后由管理员用无敏感内容的占位版本预建 `ghcr.io/shiratori3/wsl-agent-image-seeds`，确认 `private`、包数字 ID、所有者、读写名单和整个发布期间的可见性冻结。不要关联或继承公开仓权限，不向公开仓授予包访问权，避免 fork 间接读取。禁止同时改可见性、删包或转移包。REST 检查与注册表写入不是原子操作；若无法管控此窗口，不发布。工具不负责创建包、调整权限或删除版本。
5. **凭据。** 在需要读包的两个环境分别设置 `SEED_PACKAGE_ID` 变量和 `SEED_READ_TOKEN` 环境密钥；仅在 `seed-publish` 设 `SEED_WRITE_TOKEN`。不得配置同名仓库或组织级密钥兜底。权限判断同本机入口，写权限也能通过读取检查，因此请为 `seed-build` 单独配置仅有 `read:packages` 的短期凭据，勿复用个人写令牌。工作流自身 `GITHUB_TOKEN` 仅 `contents: read`、`actions: read`。不要把账号写令牌放到 Colab。

官方依据：[Runner 规格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)、[环境审批](https://docs.github.com/en/rest/actions/workflow-runs#get-the-review-history-for-a-workflow-run)、[包访问控制](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)、[私有个人包元数据](https://docs.github.com/en/rest/packages/packages#get-a-package-for-the-authenticated-user)、[GHCR 权限与认证](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)。

构建工具不随种子分发：[actions/checkout v4.2.2（MIT）](https://github.com/actions/checkout/blob/11bd71901bbe5b1630ceea73d27597364c9af683/LICENSE) 的完整提交见工作流；[Docker 官方 Python 镜像](https://hub.docker.com/_/python)的两个引用与 SHA-256 见[构建脚本](../../lib/reproduce.sh)，Python 及基础系统组件分别适用上游条款。

## 手动触发与复用

在 Actions 的「私有系统基线与 Core」中选 `main`，先选默认 `debian-13`。`ubuntu-24.04` 另起一次，不共享基线或审核。确认 `reviewed` 代表本次材料及操作已获批；不勾选则不执行。

- 首次无记录时明确勾选 `initialize`，保持 `publish=false` 试构建。不会上传；首次试构建结果随 VM 销毁。确认需发布时另发起一次 `publish=true` 的运行，首次仍需 `initialize`。这是新构建，不能把试构建的摘要当作发布摘要。
- 分别维护受控变量 `SEED_DEBIAN_PIN`、`SEED_UBUNTU_PIN`，两个环境使用相同已审批值；限制编辑者，不接收自由输入的包名、标签、地址或构建命令。每份严格 JSON 仅含 `distro`、`recipe`、`revision`、`digest`、`baseline_sha` 五个字段。变量不是密钥，须与独立可信记录核对。缺记录又未明确初始化、格式错误、跨产品、包不可读或校验失败都应停止，不删记录强制重建。
- `recipe` 是把[规范基线清单](../../lib/baseline.py)的 `archive_sha256` 固定为 64 个零后的 SHA-256，绑定目标、系统锁、基础归档、装配镜像、Docker 公钥和既定系统配方文件。已批准记录与当前配方相同就按 OCI 摘要取回原始两文件，用 `--verify-baseline` 核验，不重复系统构建；`initialize` 不覆盖有效记录。配方变化才重新执行 `--build-baseline`。两条路径均用 `--profile core --baseline … --baseline-sha256 … --reproduce …` 并复查系统锁和未初始化状态。只改应用而未触及系统配方不会使系统锁失效。
- 预检要求本机 Linux amd64 Docker、工作区至少 12 GiB 空闲和全新检出；实际峰值另看 Docker 数据盘、缓存与展开空间。脚本在断网容器中先测 `unshare`、挂载和 `mknod`，需要 `SYS_ADMIN`、`MKNOD` 和相应 seccomp、AppArmor 策略。还要能访问锁定容器、发行版归档、软件源及 Core 输入。不要为通过测试关闭宿主保护。托管机标称资源和预装 Docker 不保证预检通过。

发布步骤只发送 OCI 空配置 `{}` 和原始 `baseline.json`、`system.tar.gz`、同产品 Core `.tar.gz`，不使用 `docker export`，不发送交付目录或缓存。建立上传会话和提交对象时检查私有包身份，不在每个分片前重查；发布后按摘要回读清单。中途失败可能已留下 blob 或版本，先人工查明，勿视作已批准或自动重试。

**独立交接**：审核者核对受保护提交、运行 ID、审批人、包 ID、系统配方、生成/复用及验收结果，将发布输出的六字段记录（上述五字段加 `core_sha`）连同包 ID 和运行出处放入另行受控的签核记录，再人工更新五字段变量。`revision` 是生成这份 OCI 制品的 40 位源码提交；`digest` 是 `sha256:` 加 64 位小写十六进制 OCI 清单摘要，`baseline_sha` 是 `baseline.json` 摘要，清单再绑定 `system.tar.gz`；`core_sha` 是原始 Core 文件摘要。三者不能互换。OCI 注解和同目录哈希不是签名或可信来源，不能从可变标签、同一下载目录或日志自动建立信任。

## Debian 原生隔离能力预检

这是独立的[手动工作流](../../.github/workflows/native-probe.yml)，**默认关闭，只测试合成输入，不生成基线**。原有 `seed.yml` 仍走 Docker，失败不自动切换。原 Docker 试构建在设置根挂载递归私有传播时收到 `EACCES`；这不是具体安全策略的审计结论，也不说明原生 VM 一定允许相同操作。

[GitHub 托管 Runner 说明](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges)允许标准 Linux VM 使用免密 `sudo`，但不保证每种内核操作可用。仅按[服务条款](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions)测试本仓所需能力，不适用于 `ubuntu-slim`、自托管机或开发者本机。不要在本机执行探针或提权命令。离线验证仅运行 `python3 -IB -m unittest discover -s tests -p 'test_native_probe*.py'`，系统调用和启动链均使用替身。

1. 先审本次受保护 `main` 的工作流、[普通用户入口](../../lib/native_probe.py)、复用的 [Git 与 API 核验](../../lib/seed_ci.py)和[固定探针](../../lib/native_probe_inner.py)。修改探针须重新审查代码和 `sha256sum lib/native_probe_inner.py`，再更新入口的 `INNER_SHA256`。摘要防止误换，不能代替对同一提交的审核。
2. 另获一次授权后，仅在官方仓库对新提交手动派发 `native-probe.yml`，选 `main`，同时勾选 `probe_debian13` 和 `reviewed`。不要触发 `seed.yml`。复用仅允许 main 的 `seed-build`，只读 `contents`，不用 GHCR、缓存、制品上传或发布环境。不勾选会跳过，跳过不算通过；不重跑旧任务。
3. 入口核对托管 Ubuntu 24.04 x64、首次运行、干净检出、固定探针摘要和受保护分支的当前 SHA。只将已核验的 Git 对象字节经标准输入传递，不让提权后的解释器打开工作区脚本。固定 `sudo -n` 后再次清空环境，清除附加组、继承和环境能力，仅保留 `SYS_ADMIN`、`MKNOD` 并设置 `no_new_privs`。用系统自带的 [setpriv](https://manpages.ubuntu.com/manpages/noble/en/man1/setpriv.1.html) 和 [unshare](https://manpages.ubuntu.com/manpages/noble/en/man1/unshare.1.html) 建立私有挂载、PID、IPC、网络命名空间和独立 proc；不修改宿主策略。
4. 只在私有临时文件系统中模拟 `proc`、`tmpfs`、独立 `devpts`、设备节点和输入绑定只读重挂，检查网络隔离并逆序卸载。成功必须同时有固定成功回执、零退出码、空错误流和父挂载视图一致。保留运行链接、提交、脱敏结论和零制品证据。权限拒绝、信号、超时、清理不确定、输出异常或验证不全均停止，不能关闭防护、增加权限或改用另一条路径继续。

5. [预检 #3](https://github.com/shiratori3/wsl-agent-image/actions/runs/52510590204)验证了前述能力。仅有未启用回环接口时，`/proc/self/net/route` 可能直接返回文件末尾。两次精确空读后还必须向本地内核查询 IPv4 全表，收到完整、未过滤的零记录终止消息。异常响应、非空畸形表头、IPv4 路由记录均拒绝；IPv6 记录仅允许回环接口上的拒绝路由。不向网络接口发包。
6. [预检 #4](https://github.com/shiratori3/wsl-agent-image/actions/runs/52515018349)增加了子根隔离检查。只在已核实的私有 `/tmp` 创建 Unix 路径套接字哨兵，不监听、不连接。监督进程另建挂载、UTS 和 PID 空间；子 PID 1 切换到临时根，分离旧根，关闭全部继承描述符，清空环境和当前可用能力。要求当前根、工作目录和 `/proc/1/root` 相同，哨兵不可见；挂载表只允许只读根、只读输入、只读 proc 及限额可写 `/work`。监督进程等待子进程退出，外层检查父视图和哨兵，逆序卸载。52–59 为本段固定失败码，不能仅以 Checkout 清理成功推断探针成功。

**通过也不是构建许可。** 只有固定合成子进程脱离旧根；监督端仍能看到宿主，初始用户命名空间和能力上限未改变。网络命名空间本身不隔离路径套接字，只读 proc 仍可能提供内核信息。验证一个哨兵、关闭描述符和丢弃当前能力，不证明可安全执行外部代码。探针不运行安装脚本、APT、chroot 或任何目标归档中的程序。

## Debian 原生离线选材

仅面向维护者。使用普通 Linux 用户和已审、无并发写入的独立源码树；入口会加载仓库 Python 代码，不能用于不可信检出。下列命令仅核对选材，要求 Python 支持 Linux memfd 和文件封印；构建工程另见 [mkosi](MKOSI.md)：

```bash
/usr/bin/python3 -IBS lib/native_plan.py plan
/usr/bin/python3 -IBS lib/native_plan.py audit
/usr/bin/python3 -IB -m unittest discover -s tests -p 'test_native*.py'
```

`plan` 只读源码，计算 [Debian 选材](../../lib/native_inputs.py)和[分阶段草案](../../lib/native_plan.py)的身份。`audit` 另从固定的 `.tmp/debian13-agent-reproduce/` 读取原件，不下载、不解包、不运行其中的程序。只打开指定相对路径，拒绝链接、非普通文件、异常属主和组或其他人可写的输入。每阶段最多 1 GiB，在不可执行的匿名内存文件中封印，再按偏移逐件复算 SHA-256；要求 Linux 支持 `MFD_NOEXEC_SEAL`，不回退到工作区文件。需要足够内存，退出作用域即关闭，不留下可转交的缓存快照。

- 基线只取官方 WSL、Docker APT 公钥及系统锁要求的 deb；裁减后的 Debian 锁有 256 行、124 件 deb，其余由基础归档提供。`libatomic1` 保留并标为 manual。须核对已安装集合和标记；系统层在创建 `agent` 之前结束。
- Core 仅核对 21 件有独立字节摘要的原件（包括许可、对应源码、chezmoi），不读取 zinit、p10k 的 Git bundle。两项提交号不是 bundle 字节证明；须独立批准原件，并在隔离环境核验对象、提交和引用。不能把同目录摘要或本次读数当信任根。
- 审计退出 0 只表示所列子集通过。`wsl-agent-native-input-draft-v1` 不含可用运行时摘要或产物摘要，不能填入 `SEED_DEBIAN_PIN`，不能复用 Docker `baseline.json`、进入 OCI、发布或作为 Core 种子。正式配方还须绑定受保护的 Git 对象、准确工具链、隔离策略、完整模板与导出器；Core 另绑定实际基线清单及归档的独立摘要。

### 为什么不能直接接入现有安装脚本

[原基线入口](../../build.sh)先在装配环境解包；[系统步骤](../../lib/base.sh)和[应用步骤](../../lib/provision-apps.sh)以 `/proc/1/root` 与当前根不同为 chroot 守卫，与新子根要求相反。不要删除守卫或让宿主 `sudo` 直接执行。锁定的软件包仍有维护脚本和触发器。

优先使用独立、无凭据、断网的一次性构建虚拟机，在客体内解包和安装。原生同内核方案只有证明以下各项后才可另审；缺一即停：

1. 控制面不传 GitHub 令牌、环境变量、代理、宿主解析配置、控制文件或继承句柄。隔离前只处理已签核的输入字节，不把仓库、缓存、宿主设备或管理套接字挂入目标。联网取材与离线安装分开。
2. 预先获批的不重叠 UID/GID 映射须覆盖所有系统账号及 `agent`，不得映射宿主 root 或实际用户。验证切换身份、附加组、受限设备实际可用性和系统调用策略；不能让安装脚本持有宿主 `SYS_ADMIN`、`MKNOD`。当前只测设备节点元数据，不证明这一点。
3. 监督超时、资源上限、进程树回收和卸载。安装方不持有宿主输出句柄；停止所有进程后由独立导出器写入有界、全新的普通文件，核对所有者、硬链接、ACL、扩展属性、文件能力及 setuid/setgid 往返。分别按[系统锁与未初始化基线](../../lib/baseline.py)和[锁定 Core](../../image.py)核验；拒绝不明残留或权限降级。

### 公开案例的适用范围

以下是标准 GitHub 托管 Ubuntu 作业的固定源码与成功记录，仅供审查，不导入 Action 或运行其脚本：

- [mkosi Debian 作业](https://github.com/systemd/mkosi/actions/runs/34244500628/job/102123669666)（`ubuntu-24.04`，[工作流 119–146](https://github.com/systemd/mkosi/blob/0808f37d8c9d74c337b341f6b519279b74a0bccf/.github/workflows/ci.yml#L119-L146) → [脚本 121–137](https://github.com/systemd/mkosi/blob/0808f37d8c9d74c337b341f6b519279b74a0bccf/tools/integration-test-setup.sh#L121-L137)）：可借鉴[切根和分离旧根](https://github.com/systemd/mkosi/blob/0808f37d8c9d74c337b341f6b519279b74a0bccf/mkosi/sandbox.py#L1682-L1692)，不能照搬[改宿主安全策略](https://github.com/systemd/mkosi/blob/0808f37d8c9d74c337b341f6b519279b74a0bccf/action.yaml#L62-L84)。
- [systemd Debian stable 作业](https://github.com/systemd/systemd/actions/runs/44187263088/job/134407002570)（`ubuntu-24.04`，[工作流 181–214](https://github.com/systemd/systemd/blob/d26f3cbfbfb52882012803a15be869b112d55539/.github/workflows/mkosi.yml#L181-L214) → [Meson 3054–3070](https://github.com/systemd/systemd/blob/d26f3cbfbfb52882012803a15be869b112d55539/meson.build#L3054-L3070)）：工具树与产品分开；[同一类 mkosi 准备步骤](https://github.com/systemd/mkosi/blob/131adaca5eb5f1551bc564ae4497ff940890a374/action.yaml#L62-L84)也修改宿主，不是独立的隔离证明。
- [第三方 mmdebstrap Ubuntu 作业](https://github.com/arfshl/pd-custom-rootfs/actions/runs/25978742150)（`ubuntu-latest`，[内联命令 85–134](https://github.com/arfshl/pd-custom-rootfs/blob/ede56b23c26f2f9b2e4dd1fa326291508f4de9b5/.github/workflows/ubuntu-lts.yml#L85-L134)）：可参考目录构建与封包分段；不接受 HTTP 下载后在宿主安装、绑定宿主 `/dev`、`/proc`、`/sys` 或联网 chroot。
- [debuerreotype 作业](https://github.com/debuerreotype/debuerreotype/actions/runs/52050229320)（`ubuntu-24.04`，[工作流 80–109](https://github.com/debuerreotype/debuerreotype/blob/3810b6ea2f2921943bd98a65b7e1df5e466f5c31/.github/workflows/ci.yml#L80-L109) → [验证脚本 30](https://github.com/debuerreotype/debuerreotype/blob/3810b6ea2f2921943bd98a65b7e1df5e466f5c31/.validate-debian.sh#L30) → [容器参数 49–65](https://github.com/debuerreotype/debuerreotype/blob/3810b6ea2f2921943bd98a65b7e1df5e466f5c31/docker-run.sh#L49-L65)）：可借鉴快照复核，实际装配在放宽隔离的 Docker 容器内，不是原生先例。

## Colab 仅拉取 Core

**同一会话从公开构建转入私有拉取前**，先确认没有残留的构建进程，从构建账号不可写的副本恢复已核验源码，并按独立保存的摘要复核运行层。无法确认时，不要签发或传入私有授权。

Ubuntu 不公开，仅本人可从本人私有 GHCR 或本地使用。2027-01-01 的 `e95c170` 实测先完成 Debian Full，恢复干净源码并确认无构建进程后，才接收临时加密授权，拉取本人私有 Ubuntu Core 并完成 Full 静态装配和校验；未进行 WSL 实装。Full 运行层默认强制 Landlock，实测 `ENOSYS` 后仅在无敏感数据的临时隔离环境显式采用[例外](PUBLIC-CORE.md#full-从空缓存生成)，失去文件系统与跨域信号隔离，seccomp 仍强制启用。旧配方须在新目录重新生成。

**优先从本机转交临时读取授权。** 这需要另备可信传输程序，仓库不代管 Colab 登录态或建立隧道。例如，外部程序通过官方 CLI 新建独占 CPU 会话，核对远端检出提交，通过该认证会话取得运行时的一次性公钥。本机调用 `scripts/pull_seed.py` 的 `issue_grant(client, package_id, digest)` 核验私有包身份并申请该包的 GHCR `pull` 授权；仅传加密后的返回值，远端在内存解密后通过 `subprocess.run(..., input=...)` 送入下方命令，将 `--token-stdin` 换为 `--grant-stdin`。完成或异常时立即释放会话并复查。

该模式信任传输程序及本机的元数据核验，接收端不再访问 GitHub REST。管道本身不能证明发送者身份，授权不是独立签名，不接受来自文件或不可信发送者的授权。须在 3 分钟内开始请求；程序限定清单摘要，但授权本身的范围是整个包，实际有效期由 GHCR 决定。下方为直接使用专用读令牌的交互备选。

仅在获准的私有、无其他使用者的运行时使用。先自行准备已验的完整源码（包括锁文件），在源码根目录执行；独立核对将执行的代码与启动解释器，不从 GHCR 下载工具或执行归档内容。以下为可直接粘贴的 Python 单元。输入来自独立签核记录；令牌使用本次专用只读 PAT，隐藏输入经管道交给隔离子进程，不写参数、磁盘、环境变量或单元源码。不要在共享笔记本、调试器、会记录输入的终端或含未知扩展的会话输入。托管运行时仍可接触明文；用后撤销专用令牌并按约定销毁运行时。

```python
import getpass, os, pathlib, subprocess, sys, tempfile, warnings

root = pathlib.Path.cwd().resolve()
if not (root / "scripts/pull_seed.py").is_file() or sys.version_info < (3, 11):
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
publisher = input("已审来源（local 或 workflow）：").strip()
recipe = input("回执 recipe SHA-256：").strip()
cmd = [sys.executable, "-IB", "scripts/pull_seed.py", "--token-stdin", "--package-id", pkg,
       "--publisher", publisher, "--recipe-sha256", recipe,
       "--distro", distro, "--revision", revision, "--digest", digest,
       "--baseline-sha256", base_sha, "--seed-sha256", core_sha, "--output", str(work / "seed")]
if publisher == "local":
    cmd += ["--system-sha256", input("回执 system_sha：").strip()]
with warnings.catch_warnings():
    warnings.simplefilter("error", getpass.GetPassWarning)
    subprocess.run(cmd, input=getpass.getpass("仅 read:packages 的专用令牌：").encode("ascii"),
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, check=True)
seed = work / "seed" / name
print("已验 Core：", seed, "当前 UID：", os.getuid())
```

普通终端可直接用 `python3 -IB scripts/pull_seed.py --help` 查看参数；去掉 `--token-stdin` 即隐藏输入。工具只接受固定私有包、固定清单摘要和独立文件摘要，仅允许到指定 GitHub CDN 的无认证下载重定向。输出父目录须本人所有且 `0700`，子目录不得存在或经链接。只下载 Core，不解包；核验源码绑定、系统锁和未初始化状态后才发布本地文件。使用本地磁盘，不要直接在 Drive/FUSE 上读写装配目录。检查容量，包括私有快照、应用输入、临时展开和最终产物。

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
