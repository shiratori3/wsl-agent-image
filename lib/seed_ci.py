"""仅供受保护的手动工作流调用；三个步骤不共享进程或凭据。"""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import ssl
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".tmp/seed-ci"
REPO = "shiratori3/wsl-agent-image"
PACKAGE = REPO + "-seeds"
REF = "refs/heads/main"
TARGETS = {"debian-13": ("SEED_DEBIAN_PIN", "debian13-agent.tar.gz"),
           "ubuntu-24.04": ("SEED_UBUNTU_PIN", "ubuntu2404-agent.tar.gz")}
SHA = "[0-9a-f]{64}"
REV = "[0-9a-f]{40}"
PIN = {"distro": r"debian-13|ubuntu-24\.04", "recipe": SHA, "revision": REV,
       "digest": "sha256:" + SHA, "baseline_sha": SHA}
API_LIMIT = 1024 * 1024


class Refusal(ValueError):
    """仅承载本模块固定的可公开提示。"""


class StageFailure(Refusal):
    """只记录调用点指定的阶段，原始异常不用于展示。"""


@contextmanager
def phase(label):
    try:
        yield
    except (Exception, SystemExit) as exc:
        raise StageFailure(label) from exc


GENERATE = "生成系统基线"
ASSEMBLE = "Core 装配"
STAGES = ("Git 来源核对", "Docker 与磁盘预检", GENERATE, "验基线", ASSEMBLE, "验 Core")
PROGRESS = (
    ("START 1/3 检查断网容器挂载权限和源码", "1/3 权限预检"),
    ("OK 1/3 容器与源码", "1/3 预检完成"),
    ("START 2/3 获取锁定输入并构建应用", "2/3 下载锁定输入"),
    ("OK 2/3 锁定输入", "2/3 输入完成"),
    ("START 3/3 断网装配、封包与验收", "3/3 断网装配"),
    ("[debian13-agent-build] START 基础系统", "3/3 基础系统"),
    ("[debian13-agent-build] OK 基础系统", "3/3 基础系统完成"),
    ("[debian13-agent-build] START 应用制品", "3/3 应用制品"),
    ("[debian13-agent-build] OK 应用制品", "3/3 应用制品完成"),
    ("[debian13-agent-build] START 收尾", "3/3 收尾"),
    ("[debian13-agent-build] OK 收尾", "3/3 封包与验收"),
)
PREFLIGHT = ("namespace", "assets", "tmpfs", "proc", "mknod")
UNSHARE = {
    "unshare failed": ("命名空间创建", 1),
    "pidfd_open failed": ("子进程管理（pidfd_open）", 1),
    "fork failed": ("子进程管理（fork）", 1),
    "prctl failed": ("子进程管理（prctl）", 1),
    "cannot change root filesystem propagation": ("根挂载递归 private 传播设置", 1),
    "failed to execute bash": ("执行 bash", 126),
}
PERMISSIONS = {"Permission denied": "EACCES", "Operation not permitted": "EPERM"}


def namespace_detail(stdout, stderr):
    # 只认可本项目预检调用的 util-linux 英文原句。两个流分别核对顺序，
    # 不根据容器退出码、权限错误或通用的 AppArmor 排查提示反推具体操作。
    if not stdout.endswith("\n") or not stderr.endswith("\n"):
        return ""
    for stream in (stdout, stderr):
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f\ufffd]|::", stream):
            return ""
    # 外层可能在预检前输出工作目录和拉取进度，之后打印清理结果及固定提示。
    probe = PROGRESS[0][0] + "\nSEED_PREFLIGHT_STEP=namespace\n"
    before, found, after = stdout.partition(probe)
    if not found or (after and not re.fullmatch("RESULT 失败；[^\n]*\n", after)):
        return ""
    prefix, found, error = stderr.partition("unshare: ")
    if not found:
        return ""
    error = error.removesuffix("[debian13-agent-build] 预检失败：请检查装配镜像、源码、Docker 挂载权限及 AppArmor 策略\n")
    if ((prefix and not prefix.endswith("\n"))
            or re.search(r"SEED_PREFLIGHT|unshare\s*:|(?:START|OK) [123]/3|permission denied|operation not permitted"
                         r"|\[debian13-agent-build\] (?:START|OK)", before + after + prefix, re.I)):
        return ""
    for operation, (label, code) in UNSHARE.items():
        for reason, symbol in PERMISSIONS.items():
            if error == f"{operation}: {reason}\nSEED_PREFLIGHT_EXIT={code}\n":
                return f"；命名空间分项={label}；错误码={symbol}"
    return ""


def progress(stdout, stderr):
    # 只沿复现脚本的固定顺序前进，不把嵌套封包的 START 1/3 当作又一次权限预检。
    index = 0
    steps = []
    for line in stdout.split("\n")[:-1]:
        if index < len(PROGRESS) and line == PROGRESS[index][0]:
            index += 1
        elif index == 1 and line.startswith("SEED_PREFLIGHT_STEP="):
            steps.append(line.partition("=")[2])
    if not index:
        return ""
    result = "；进度=" + PROGRESS[index - 1][1]
    if index == 1:
        if steps and tuple(steps) == PREFLIGHT[:len(steps)]:
            result += "；预检步骤=" + PREFLIGHT[len(steps) - 1]
        codes = [s.partition("=")[2] for s in stderr.split("\n")[:-1] if s.startswith("SEED_PREFLIGHT_EXIT=")]
        if len(codes) == 1 and re.fullmatch("[1-9][0-9]{0,2}", codes[0]) and int(codes[0]) <= 255:
            result += f"；预检内部退出码={int(codes[0])}"
    return result


# 优先识别具体错误，避免把 Docker 的通用包装或排查建议当作根因。
ERRORS = (
    (r"no space left on device|disk quota exceeded|not enough free space|空间不足", "空间不足"),
    (r"^unshare:[^\n]*(?:permission denied|operation not permitted)", "unshare 权限不足"),
    (r"^mount:[^\n]*(?:permission denied|operation not permitted|must be superuser)", "mount 权限不足"),
    (r"^mknod:[^\n]*(?:permission denied|operation not permitted)", "mknod 权限不足"),
    (r"too many requests|toomanyrequests|rate limit exceeded|"
     r"(?:http(?: error|/[^ \n]+)?|status code:?|returned error:) 429\b", "请求限流"),
    (r"could not resolve host|temporary failure (?:in name resolution|resolving)|no such host|"
     r"name or service not known|server misbehaving|curl: \(6\)", "DNS 解析失败"),
    (r"x509:|tls handshake|certificate verify failed|ssl certificate|certificate_verify_failed|curl: \((?:35|60)\)", "TLS 失败"),
    (r"cannot connect to the docker daemon|is the docker daemon running|permission denied[^\n]*docker(?:\.sock| daemon socket)"
     r"|docker\.sock:[^\n]*(?:connection refused|no such file)", "Docker daemon 不可用"),
    (r"apparmor=[\"']denied[\"']|apparmor[^\n]*(?:failed to load|unable to apply|permission denied)",
     "AppArmor 策略错误"),
    (r"oci runtime (?:create|start) failed|failed to (?:create task for container|start shim|create shim task)"
     r"|error response from daemon: (?:cannot start container|failed to create container)", "容器启动失败"),
    (r"manifest unknown|no such image|no matching manifest|manifest for [^\n]*not found|"
     r"(?:failed to resolve reference|error response from daemon:)[^\n]*not found", "Docker 镜像不存在或不匹配"),
    (r"(?:sha-?256|摘要|校验和)[^\n]{0,40}(?:不匹配|不符|失败)|校验失败|hash sum mismatch|"
     r"(?:digest|checksum) mismatch|did not match the expected digest", "校验失败"),
    (r"http(?: error|/[12](?:\.[01])?)? [45][0-9]{2}|(?:status code:?|returned error:) [45][0-9]{2}"
     r"|unexpected status from (?:head|get) request|curl: \(22\)", "HTTP 请求失败"),
    (r"pull access denied|failed to (?:pull|resolve reference|copy: httpreadseeker)|error pulling image"
     r"|error response from daemon:[^\n]*(?:pull|manifest|registry|unauthorized)", "Docker 镜像拉取失败"),
    (r"connection (?:timed out|reset|refused)|i/o timeout|network is unreachable|curl: \((?:7|28)\)", "网络连接失败"),
)


def diagnostic(label, exc):
    result = "种子步骤失败；阶段=" + label
    status = 1
    category = "未分类"
    if type(exc) is subprocess.CalledProcessError:
        code = exc.returncode
        if type(code) is int and -127 <= code <= 255 and code:
            status = code if code > 0 else 128 - code
            result += f"；外层退出码={code}"
        stdout, stderr = (s.decode("utf-8", "replace") if type(s) is bytes else s if type(s) is str else ""
                          for s in (exc.stdout, exc.stderr))
        if label in (GENERATE, ASSEMBLE):
            result += progress(stdout, stderr)
        evidence = stderr + "\n" + stdout
        for pattern, name in ERRORS:
            if re.search(pattern, evidence, re.I | re.M):
                category = name
                break
        if (label in (GENERATE, ASSEMBLE) and type(code) is int and code == 1
                and category == "unshare 权限不足"):
            result += namespace_detail(stdout, stderr)
    elif isinstance(exc, UnicodeError):
        category = "输出解码失败"
    elif isinstance(exc, FileNotFoundError):
        category = "缺少文件或程序"
    elif isinstance(exc, PermissionError):
        category = "访问权限不足"
    elif type(exc) is Refusal:
        category = "门禁或输入检查失败"
    elif label == "验 Core" and isinstance(exc, ValueError):
        category = "校验失败"
    return status, result + "；类别=" + category


def require(ok, message):
    if not ok:
        raise Refusal(message)


def checked(value, pattern=SHA):
    require(isinstance(value, str) and re.fullmatch(pattern, value), "种子标识或摘要格式错误")
    return value


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "记录字段重复")
    return dict(pairs)


def select(raw, distro, recipe, initialize):
    checked(recipe)
    if raw == "":
        require(initialize, "缺少基线记录，首次构建须明确选择初始化")
        return None
    pin = json.loads(raw, object_pairs_hook=unique)
    require(type(pin) is dict and pin.keys() == PIN.keys(), "基线记录字段错误")
    require(pin["distro"] == distro, "基线记录与目标发行版不符")
    for name, pattern in PIN.items():
        checked(pin[name], pattern)
    return pin if pin["recipe"] == recipe else None


def command(*args):
    # 不继承令牌、代理、工作流控制文件、Git 覆盖项或远端 Docker 上下文。
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(WORK / "home")}
    return subprocess.run(args, cwd=ROOT, env=env, check=True, capture_output=True).stdout.decode()


def source(stage):
    e = os.environ
    revision = checked(e["GITHUB_SHA"], REV)
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": REF, "GITHUB_REF_PROTECTED": "true", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/seed.yml@{REF}",
        "GITHUB_WORKFLOW_SHA": revision, "GITHUB_WORKSPACE": str(ROOT),
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "SEED_REVIEWED": "true",
    }
    require(all(e.get(k) == v for k, v in expected.items()), "工作流来源或材料确认不符")
    distro = e["SEED_DISTRO"]
    require(distro in TARGETS and stage in ("prepare", "build", "publish"), "目标或阶段错误")
    for key in ("SEED_INITIALIZE", "SEED_PUBLISH"):
        require(e[key] in ("true", "false"), "工作流开关无效")
    require(stage != "publish" or e["SEED_PUBLISH"] == "true", "试构建禁止发布")
    needs_read = stage == "prepare" and (e["SEED_PUBLISH"] == "true" or bool(e[TARGETS[distro][0]]))
    require((stage == "publish") == bool(e.get("SEED_WRITE_TOKEN"))
            and needs_read == bool(e.get("SEED_READ_TOKEN"))
            and (stage != "build") == bool(e.get("SEED_API_TOKEN")), "凭据缺失或阶段错误")
    with phase("Git 来源核对"):
        require(command("git", "rev-parse", "HEAD").strip() == revision
                and not command("git", "status", "--porcelain", "--untracked-files=all"),
                "检出提交或工作树不符")
    return distro, revision


def api(path, token):
    require(token, "缺少权限核验凭据")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    conn = http.client.HTTPSConnection("api.github.com", timeout=30, context=context)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token,
                                           "User-Agent": "wsl-agent-image-seed"})
        with conn.getresponse() as response:
            require(response.status == 200, "GitHub 权限或来源不可确认")
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            require((transfer is None or (transfer.lower() == "chunked" and length is None))
                    and response.getheader("Content-Encoding", "identity").lower() == "identity",
                    "GitHub 响应编码不符")
            if length is not None:
                require(re.fullmatch("[0-9]{1,10}", length) and int(length) <= API_LIMIT, "GitHub 响应大小异常")
            raw = response.read(API_LIMIT + 1)
            require(len(raw) <= API_LIMIT and (length is None or len(raw) == int(length)), "GitHub 响应越界或截断")
            declared = response.getheader("X-OAuth-Scopes", "").strip()
            scopes = {s.strip() for s in declared.split(",")} if declared else set()
            return json.loads(raw, object_pairs_hook=unique), scopes
    finally:
        conn.close()


def check_origin(revision):
    token = os.environ.pop("SEED_API_TOKEN")
    branch, _ = api(f"/repos/{REPO}/branches/main", token)
    require(branch["name"] == "main" and branch["protected"] is True and branch["commit"]["sha"] == revision,
            "已不是受保护 main 的当前提交")
    if os.environ["SEED_PUBLISH"] == "true":
        run = checked(os.environ["GITHUB_RUN_ID"], "[1-9][0-9]*")
        reviews, _ = api(f"/repos/{REPO}/actions/runs/{run}/approvals", token)
        actor = os.environ["GITHUB_ACTOR"].lower()
        require(any(r["state"] == "approved" and r["user"]["type"] == "User"
                    and r["user"]["login"].lower() != actor
                    and any(item["name"] == "seed-publish" for item in r["environments"])
                    for r in reviews), "未取得独立发布审批")


def authorization(write):
    package_id = checked(os.environ.get("SEED_PACKAGE_ID"), "[1-9][0-9]{0,19}")
    if write:
        require(os.environ["SEED_PUBLISH"] == "true" and os.environ.get("SEED_PREPARED_ID") == package_id,
                "审批的私有包与准备阶段不一致")
    pat = os.environ.pop("SEED_WRITE_TOKEN" if write else "SEED_READ_TOKEN")
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", pat), "包凭据格式无效")
    user, scopes = api("/user", pat)
    require(user["login"] == "shiratori3", "令牌账号必须是私有包所有者")
    require(not scopes or "write:packages" in scopes or (not write and "read:packages" in scopes),
            "写入需要 write:packages" if write else "读取需要 read:packages 或 write:packages")
    registry = runpy.run_path(str(ROOT / "lib/seed_registry.py"))["Registry"](
        PACKAGE, user["login"], pat, write=write, readonly_pat=not write)
    require(registry.private() is True and type(registry.package_id) is int and str(registry.package_id) == package_id,
            "未确认指定 ID 的私有包")
    return registry


def preflight():
    require(not os.path.lexists(ROOT / ".tmp"), "需要无缓存的全新检出")
    require(command("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}").strip()
            == "linux/amd64", "需要本机 Linux amd64 Docker")
    require(shutil.disk_usage(ROOT).free >= 12 * 1024**3, "工作区可用空间不足 12 GiB")
    WORK.mkdir(parents=True, mode=0o700)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as stream:
        for key, value in values.items():
            print(f"{key}={value}", file=stream)


def build(oci, distro, baseline, core):
    base = ("bash", "build.sh", "--distro", distro)
    digest = os.environ["SEED_BASELINE"]
    if digest == "cold":
        with phase(GENERATE):
            log = command(*base, "--build-baseline", baseline)
            digest, = re.findall(r"^BASELINE_SHA256=([0-9a-f]{64})$", log, re.M)
    with phase("验基线"):
        args = (baseline, "--baseline-sha256", checked(digest))
        command(*base, "--verify-baseline", *args)
    with phase(ASSEMBLE):
        command(*base, "--profile", "core", "--baseline", *args, "--reproduce", WORK / "core")
    with phase("验 Core"):
        sums = (core.parent / "SHA256SUMS.txt").read_text()
        core_sha, = [line.partition("  ")[0] for line in sums.splitlines()
                     if line.partition("  ")[2] == "files/" + core.name]
        oci["verify_core"](distro, core, checked(core_sha))
    output(baseline=digest, core=core_sha)
    return f"已验收 {distro} 基线 {digest}、Core {core_sha}"


def main(stage):
    distro, revision = source(stage)
    oci = runpy.run_path(str(ROOT / "lib/seed_oci.py"))
    variable, archive = TARGETS[distro]
    baseline = WORK / "baseline"
    core = WORK / "core/files" / archive
    if stage == "build":
        return build(oci, distro, baseline, core)
    check_origin(revision)
    recipe = checked(oci["recipe"](distro))
    if stage == "prepare":
        raw = os.environ[variable]
        pin = select(raw, distro, recipe, os.environ["SEED_INITIALIZE"] == "true")
        with phase("Docker 与磁盘预检"):
            preflight()
        if raw or os.environ["SEED_PUBLISH"] == "true":
            registry = authorization(False)
            if pin:
                oci["fetch_baseline"](registry, distro, pin["revision"], pin["digest"], pin["baseline_sha"], baseline)
            output(package_id=registry.package_id)
        output(baseline=pin["baseline_sha"] if pin else "cold")
        return "已提取锁定基线" if pin else "配方变化或显式初始化，将冷构建"
    digest = checked(os.environ["SEED_BASELINE"])
    core_sha = checked(os.environ["SEED_CORE"])
    registry = authorization(True)
    record = oci["publish"](registry, distro, revision, baseline, digest, core, core_sha)
    require(record == dict(distro=distro, recipe=recipe, revision=revision, baseline_sha=digest,
                           digest=checked(record["digest"], PIN["digest"]), core_sha=core_sha),
            "发布记录与本次构建不符")
    return (f"私有种子发布记录： {json.dumps(record, sort_keys=True)}\n"
            f"独立复核后手动更新 {variable}： {json.dumps({k: record[k] for k in PIN})}")


@contextmanager
def quiet():
    # 验收库内部还会启动 gzip 等子程序；同时隔离 Python 输出与继承的文件描述符。
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        out, err = os.dup(1), os.dup(2)
        try:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            yield
        finally:
            os.dup2(out, 1)
            os.dup2(err, 2)
            os.close(out)
            os.close(err)


def cli(argv):
    try:
        with quiet():
            summary = main(argv[1])
    except (Exception, SystemExit) as exc:
        if type(exc) is StageFailure and len(exc.args) == 1 and type(exc.args[0]) is str and exc.args[0] in STAGES:
            status, message = diagnostic(exc.args[0], exc.__cause__)
        else:
            status, message = diagnostic("工作流检查与种子处理", exc)
        print(message, file=sys.stderr)
        return status
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv))
