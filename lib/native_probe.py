"""手动预检。核准来源后只运行所选的 KVM 查询或固定的合成隔离探针。"""

import errno
import fcntl
import grp
import hashlib
import os
from pathlib import Path
import platform
import pwd
import re
import runpy
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
CI = runpy.run_path(str(ROOT / "lib/seed_ci.py"))
INNER = "lib/native_probe_inner.py"
INNER_SHA256 = "bf307fbfcebbf4b0b2b72de4d8c96cfb36f216dc7808cb63b0ca439df34e7630"
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# 仅使用本次进程的主组，不创建账号，也不把工作流用户加入设备组。
KVM_COMMAND = (
    "/usr/bin/sudo", "-n", "--", "/usr/bin/env", "-i", "PATH=" + PATH, "LC_ALL=C.UTF-8",
    "/usr/bin/setpriv", "--reuid=60001", "--regid=kvm", "--clear-groups", "--no-new-privs",
    "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
    "/usr/bin/timeout", "--kill-after=2s", "10s", "/usr/bin/python3", "-IBS", "-",
)
KVM_ERRORS = {31: "identity", 32: "capabilities", 33: "device", 34: "open_rw_denied",
              35: "open_rw_failed", 36: "api_failed", 37: "api_unexpected", 38: "process",
              39: "qemu_loader", 40: "qemu_exit", 41: "qmp", 42: "acceleration", 124: "timeout"}
# sudo 前后分别清空环境。受限的 timeout 监督整个 unshare 进程组，隔离内不启动构建程序。
COMMAND = (
    "/usr/bin/sudo", "-n", "--", "/usr/bin/env", "-i", "PATH=" + PATH, "LC_ALL=C",
    "/usr/bin/setpriv", "--regid=0", "--clear-groups", "--no-new-privs",
    "--bounding-set=-all,+sys_admin,+mknod", "--inh-caps=-all", "--ambient-caps=-all",
    "/usr/bin/timeout", "--kill-after=3s", "20s",
    "/usr/bin/unshare", "--mount", "--propagation", "private", "--pid", "--ipc", "--net",
    "--fork", "--kill-child", "--mount-proc", "--", "/usr/bin/python3", "-IBS", "-",
)
NETWORK_FAILURES = {
    41: "检查异常", 60: "接口枚举失败", 61: "接口集合缺失或异常", 62: "存在额外接口",
    63: "IPv4 路由表读取失败", 64: "IPv4 非空表头格式异常", 65: "IPv4 路由表有记录",
    66: "IPv6 路由表读取失败", 67: "IPv6 路由记录格式异常", 68: "IPv6 路由不属于回环接口",
    69: "IPv6 路由未标记为拒绝", 70: "本地查询套接字创建失败", 71: "接口标志查询失败",
    72: "接口标志响应异常", 73: "缺少回环标志", 74: "回环接口已启用",
    75: "IPv4 空读后内核查询失败", 76: "IPv4 空读后未取得完整空表证明",
    78: "IPv4 表头列不匹配", 79: "IPv4 空读后仍有数据",
    80: "接口枚举被拒绝", 83: "IPv4 路由表读取被拒绝", 86: "IPv6 路由表读取被拒绝",
    90: "本地查询套接字创建被拒绝", 91: "接口标志查询被拒绝",
    95: "IPv4 空读后内核查询被拒绝",
}
FAILURES = {
    40: "身份、PID 或能力集合", 42: "挂载传播", 43: "私有暂存",
    44: "proc", 45: "tmpfs", 46: "devpts", 47: "设备节点", 48: "合成绑定",
    49: "只读重挂", 50: "卸载或清理", 51: "探针异常",
    52: "合成子进程或回收", 53: "子命名空间", 54: "合成根挂载", 55: "旧根分离",
    56: "文件描述符或降权", 57: "根视图或路径套接字", 58: "读写隔离", 59: "父视图或哨兵",
    124: "执行超时",
}


TRIALS = {"core-trial": "debian-13", "noble-core-trial": "ubuntu-24.04"}


def approved_source(*, kvm=False, process=False):
    e = os.environ
    revision = CI["checked"](e["GITHUB_SHA"], CI["REV"])
    repo, ref = CI["REPO"], CI["REF"]
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": repo,
        "GITHUB_REPOSITORY_ID": "1515358422", "GITHUB_REF": ref, "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{repo}/.github/workflows/native-probe.yml@{ref}",
        "GITHUB_WORKFLOW_SHA": revision, "GITHUB_WORKSPACE": str(ROOT), "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "PROBE_DEBIAN13": "false" if kvm else "true", "PROBE_KVM": "true" if kvm else "false",
        "KVM_PROCESS": "true" if process else "false", "PROBE_REVIEWED": "true",
    }
    stage = e.get("KVM_STAGE")
    live = stage == "baseline" or stage in TRIALS
    if ((process and not kvm) or stage not in (("api", "qemu", "baseline", *TRIALS) if process else ("api",))
            or not re.fullmatch("[0-9a-f]{64}" if live else "", e.get("KVM_JOB_SHA", ""))
            or not all(re.fullmatch("[0-9a-f]{64}" if stage in TRIALS else "", e.get(k, ""))
                       for k in ("KVM_ZINIT_SHA", "KVM_P10K_SHA"))
            or not all(e.get(k) == v for k, v in expected.items()) or os.geteuid() == 0
            or any(k.startswith("SEED_") for k in e) or os.path.lexists(ROOT / ".tmp")):
        raise ValueError
    release = platform.freedesktop_os_release()
    if release.get("ID") != "ubuntu" or release.get("VERSION_ID") != "24.04":
        raise ValueError
    git = CI["command"]
    if (git("git", "rev-parse", "HEAD").strip() != revision
            or git("git", "status", "--porcelain", "--untracked-files=all")):
        raise ValueError
    source = None
    if process:
        source = git("git", "cat-file", "blob", f"{revision}:lib/kvm_process.py").encode()
        if not source:
            raise ValueError
    elif not kvm:
        # 不让提权后的解释器打开工作树、临时脚本或任意用户指定的文件。
        source = git("git", "cat-file", "blob", f"{revision}:{INNER}").encode()
        if hashlib.sha256(source).hexdigest() != INNER_SHA256:
            raise ValueError
    branch, _ = CI["api"](f"/repos/{repo}/branches/main", e.pop("PROBE_API_TOKEN"))
    if branch["name"] != "main" or branch["protected"] is not True or branch["commit"]["sha"] != revision:
        raise ValueError
    return source


def kvm_device():
    # Linux x86_64：只允许标准 KVM 字符设备和无参数 KVM_GET_API_VERSION。
    path = "/dev/kvm"
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "device=absent"
    except OSError:
        return "device=unknown"
    if not stat.S_ISCHR(info.st_mode) or info.st_rdev != os.makedev(10, 232):
        return "device=unexpected"
    # RW 只做权限判断；实际打开和 ioctl 均不请求写入或创建 VM。
    rw = os.access(path, os.R_OK | os.W_OK, effective_ids=True, follow_symlinks=False)
    status = f"device=present rw_access={int(rw)}"
    step = "open_ro"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(info, os.fstat(fd)):
                return "device=changed"
            status += " open_ro=ok"
            step = "api"
            version = fcntl.ioctl(fd, 0xAE00)
            return status + (" api=12" if version == 12 else " api=unexpected")
        finally:
            os.close(fd)
    except OSError as exc:
        reason = {errno.EACCES: "EACCES", errno.EPERM: "EPERM", errno.ENODEV: "ENODEV",
                  errno.ENOTTY: "ENOTTY"}.get(exc.errno, "unknown")
        return f"{status} {step}={reason}"


def qemu_version():
    try:
        result = subprocess.run(("/usr/bin/qemu-system-x86_64", "--version"), cwd="/",
                                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=5, close_fds=True)
    except FileNotFoundError:
        return "absent"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    match = re.match(rb"QEMU emulator version ([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})(?=\s|$)", result.stdout)
    return match[1].decode("ascii") if match and not result.returncode and not result.stderr else "unknown"


def kvm_process(source, *, qemu_dir=None, output=None, stage="baseline"):
    try:
        before = os.lstat("/dev/kvm")
    except OSError:
        return "device=unavailable", 1
    if not stat.S_ISCHR(before.st_mode) or before.st_rdev != os.makedev(10, 232):
        return "device=unexpected", 1
    try:
        group = grp.getgrgid(before.st_gid).gr_name
        if group != "kvm" or before.st_gid == 0 or grp.getgrnam("kvm").gr_gid != before.st_gid:
            return "group=root" if before.st_gid == 0 else "group=other", 1
    except KeyError:
        return "group=unknown", 1
    if before.st_uid != 0 or stat.S_IMODE(before.st_mode) != 0o660:
        return "group=kvm mode=unexpected", 1
    # util-linux 会先按用户名再按数字解析 --reuid，两个命名空间均须空闲。
    for lookup, key in ((pwd.getpwuid, 60001), (pwd.getpwnam, "60001")):
        try:
            lookup(key)
        except KeyError:
            continue
        return "group=kvm uid=occupied", 1
    prefix = "group=kvm mode=0660"
    if output is not None:
        if qemu_dir is None or stage not in ("baseline", "core"):
            raise ValueError
        # 标准输出只传递已新建的裸盘描述符，诊断管道与回传字节完全分开。
        args = tuple("1500s" if arg == "10s" else arg for arg in KVM_COMMAND) + (stage,)
        result = subprocess.run(args, input=source, cwd=qemu_dir, env={"PATH": PATH, "LC_ALL": "C"},
                                close_fds=True, stdout=output, stderr=subprocess.PIPE, timeout=1530)
        after = os.lstat("/dev/kvm")
        if (not os.path.samestat(before, after) or before.st_mode != after.st_mode or before.st_uid != after.st_uid
                or before.st_gid != after.st_gid or before.st_rdev != after.st_rdev):
            return "device=changed", 1
        if result.returncode == 0 and re.fullmatch(
                rb"KVM_LIVE OK " + stage.encode() + rb" [1-9][0-9]{0,9} [0-9a-f]{64}\n", result.stderr):
            return result.stderr.decode("ascii").strip(), 0
        if result.returncode == 1 and re.fullmatch(
                rb"KVM_LIVE ERROR (?:platform|media|recipe|version|workspace|base|summary|build|archive|write|internal|"
                rb"browser(?:_8[0-9])?|shutdown|serial|timeout|identity|qemu_-?[0-9]{1,3}_"
                rb"(?:return|fd|input|iso|cd|vga|serial|char|rom|kernel|initrd|bios|virtio|ram|kvm|other)_"
                rb"(?:denied|eperm|missing|load|invalid|unsupported|lock|readonly|open|failed|other))\n", result.stderr):
            return result.stderr.decode("ascii").strip(), 1
        return "failure=live_protocol", 1
    args = KVM_COMMAND if qemu_dir is None else KVM_COMMAND + ("qemu",)
    result = subprocess.run(args, input=source, cwd=qemu_dir or "/", env={"PATH": PATH, "LC_ALL": "C"},
                            close_fds=True, capture_output=True, timeout=20)
    after = os.lstat("/dev/kvm")
    if (not os.path.samestat(before, after) or before.st_mode != after.st_mode or before.st_uid != after.st_uid
            or before.st_gid != after.st_gid or before.st_rdev != after.st_rdev):
        return prefix + " device=changed", 1
    expected = b"KVM_PROCESS_OK\n" if qemu_dir is None else b"KVM_QEMU_OK\n"
    if not result.returncode and not result.stderr and result.stdout == expected:
        details = "" if qemu_dir is None else " qemu=8.2.2 enabled=1 paused=1 quit=1"
        return prefix + " nonroot=1 extra_groups=0 caps=0 nnp=1 open_rw=ok api=12 closed=1 child_rc=0" + details, 0
    if not result.stdout and not result.stderr and result.returncode in KVM_ERRORS:
        return f"{prefix} failure={KVM_ERRORS[result.returncode]} child_rc={result.returncode}", 1
    return prefix + " failure=launcher_or_protocol", 1


def kvm_report():
    # 仅输出各 CPU 共有的虚拟化标志与当前工作区资源，不输出型号、路径、身份或原始命令输出。
    flags = [set(line.split(":", 1)[1].split()) for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.partition(":")[0].strip() == "flags"]
    common = set.intersection(*flags)
    memory = dict(re.findall(r"^(MemTotal|MemAvailable): +([0-9]+) kB$", Path("/proc/meminfo").read_text(), re.M))
    disk = os.statvfs(ROOT)
    version = qemu_version() if os.environ["KVM_STAGE"] == "api" else "skipped"
    return (f"KVM_PROBE {kvm_device()} vmx={int('vmx' in common)} svm={int('svm' in common)} "
            f"qemu_x86_64={version} cpus={len(os.sched_getaffinity(0))} "
            f"mem_total_MiB={int(memory['MemTotal']) // 1024} mem_available_MiB={int(memory['MemAvailable']) // 1024} "
            f"disk_available_MiB={disk.f_bavail * disk.f_frsize // (1 << 20)}")


def mount_view():
    # 只在内存比较父空间的挂载视图，不记录挂载表、设备名或路径。
    return Path("/proc/self/mountinfo").read_bytes()


def probe():
    source = approved_source()
    before = mount_view()
    if not before:
        raise ValueError
    try:
        result = subprocess.run(COMMAND, input=source, cwd="/", env={"PATH": PATH, "LC_ALL": "C"},
                                close_fds=True, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired:
        if mount_view() != before:
            return "外层超时，父挂载视图变化"
        return "外层超时，无法确认清理"
    if mount_view() != before:
        return "父挂载视图变化"
    if result.returncode == 0 and not result.stderr:
        if result.stdout == b"NATIVE_PROBE_OK\n":
            return None
        if result.stdout == b"NATIVE_PROBE_OK_IPV4_EMPTY_DUMP\n":
            print("IPv4 路由表首次读取即结束；本地内核全表查询确认零条记录")
            return None
    if not result.stdout:
        if not result.stderr and result.returncode in NETWORK_FAILURES:
            code = result.returncode
            return f"断网检查（{code}）：{NETWORK_FAILURES[code]}；父挂载视图未变"
        if not result.stderr and result.returncode in FAILURES:
            return FAILURES[result.returncode]
        # 只匹配本命令可能出现的固定原句。其他启动错误和子进程输出一律不转发。
        if result.returncode == 1:
            operations = {**CI["UNSHARE"], "mount /proc failed": ("独立 proc 初始化", 1)}
            for operation, (label, code) in operations.items():
                if code != 1:
                    continue
                for reason, symbol in CI["PERMISSIONS"].items():
                    if result.stderr == f"unshare: {operation}: {reason}\n".encode():
                        return f"{label}（{symbol}）"
    return "启动、信号或结果协议异常"


def main():
    try:
        if len(sys.argv) != 1:
            raise ValueError
        if os.environ.get("PROBE_KVM") == "true":
            process = os.environ.get("KVM_PROCESS") == "true"
            source = approved_source(kvm=True, process=process)
            print(kvm_report(), flush=True)
            if process:
                status, code = kvm_process(source)
                print("KVM_PROCESS " + status, flush=True)
                stage = os.environ["KVM_STAGE"]
                if code == 0 and stage in ("qemu", "baseline", *TRIALS):
                    job_sha = os.environ.get("KVM_JOB_SHA", "")
                    expected = None
                    if stage in TRIALS:
                        expected = {role: os.environ[f"KVM_{role.upper()}_SHA"] for role in ("zinit", "p10k")}
                    os.environ.clear()
                    os.environ.update(PATH=PATH, LC_ALL="C.UTF-8")
                    module = runpy.run_path(str(ROOT / "lib/kvm_qemu.py"))
                    return module["trial"](source, kvm_process, job_sha, expected, distro=TRIALS.get(stage, "debian-13"))
                return code
            return 0
        failure = probe()
    except (Exception, SystemExit):
        failure = "来源、输入或执行条件无法确认"
    if failure:
        print("原生预检失败：" + failure, file=sys.stderr)
        return 1
    print("Debian 13 原生合成预检通过：私有传播、断网、受限能力、旧根分离、路径套接字隔离、"
          "关闭继承描述符、独立写区、子进程回收与挂载清理；未构建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
