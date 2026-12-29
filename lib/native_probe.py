"""独立手动预检。普通用户核准来源后只传入已固定的探针字节，不接受构建参数。"""

import hashlib
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
CI = runpy.run_path(str(ROOT / "lib/seed_ci.py"))
INNER = "lib/native_probe_inner.py"
INNER_SHA256 = "27e950ac2ac7c0260f08e96e4ef8be18ea84846b40efb7b2827d1dd1d0bbc507"
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# sudo 前后分别清空环境。受限的 timeout 监督整个 unshare 进程组，隔离内不启动构建程序。
COMMAND = (
    "/usr/bin/sudo", "-n", "--", "/usr/bin/env", "-i", "PATH=" + PATH, "LC_ALL=C",
    "/usr/bin/setpriv", "--regid=0", "--clear-groups", "--no-new-privs",
    "--bounding-set=-all,+sys_admin,+mknod", "--inh-caps=-all", "--ambient-caps=-all",
    "/usr/bin/timeout", "--kill-after=3s", "20s",
    "/usr/bin/unshare", "--mount", "--propagation", "private", "--pid", "--ipc", "--net",
    "--fork", "--kill-child", "--mount-proc", "--", "/usr/bin/python3", "-IBS", "-",
)
FAILURES = {
    40: "身份、PID 或能力集合", 41: "断网", 42: "挂载传播", 43: "私有暂存",
    44: "proc", 45: "tmpfs", 46: "devpts", 47: "设备节点", 48: "合成绑定",
    49: "只读重挂", 50: "卸载或清理", 51: "探针异常", 124: "执行超时",
}


def approved_source():
    e = os.environ
    revision = CI["checked"](e["GITHUB_SHA"], CI["REV"])
    repo, ref = CI["REPO"], CI["REF"]
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": repo,
        "GITHUB_REPOSITORY_ID": "1515358422", "GITHUB_REF": ref, "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{repo}/.github/workflows/native-probe.yml@{ref}",
        "GITHUB_WORKFLOW_SHA": revision, "GITHUB_WORKSPACE": str(ROOT), "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "PROBE_DEBIAN13": "true", "PROBE_REVIEWED": "true",
    }
    if (not all(e.get(k) == v for k, v in expected.items()) or os.geteuid() == 0
            or any(k.startswith("SEED_") for k in e) or os.path.lexists(ROOT / ".tmp")):
        raise ValueError
    release = platform.freedesktop_os_release()
    if release.get("ID") != "ubuntu" or release.get("VERSION_ID") != "24.04":
        raise ValueError
    git = CI["command"]
    if (git("git", "rev-parse", "HEAD").strip() != revision
            or git("git", "status", "--porcelain", "--untracked-files=all")):
        raise ValueError
    # 不让提权后的解释器打开工作树、临时脚本或任意用户指定的文件。
    source = git("git", "cat-file", "blob", f"{revision}:{INNER}").encode()
    if hashlib.sha256(source).hexdigest() != INNER_SHA256:
        raise ValueError
    branch, _ = CI["api"](f"/repos/{repo}/branches/main", e.pop("PROBE_API_TOKEN"))
    if branch["name"] != "main" or branch["protected"] is not True or branch["commit"]["sha"] != revision:
        raise ValueError
    return source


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
    if result.returncode == 0 and result.stdout == b"NATIVE_PROBE_OK\n" and not result.stderr:
        return None
    if not result.stdout:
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
        failure = probe()
    except (Exception, SystemExit):
        failure = "来源、输入或执行条件无法确认"
    if failure:
        print("Debian 13 原生预检失败：" + failure, file=sys.stderr)
        return 1
    print("Debian 13 原生合成预检通过：私有传播、断网、受限能力、挂载与清理；未构建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
