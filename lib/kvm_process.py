"""一次性非 root 进程：默认只核对设备和 API；显式选择 qemu 才创建暂停态空机。"""

import fcntl
import grp
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


def check():
    gid = grp.getgrnam("kvm").gr_gid
    if not gid or os.getresuid() != (60001,) * 3 or os.getresgid() != (gid,) * 3 or os.getgroups():
        return 31
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    if int(status["NoNewPrivs"]) != 1 or any(int(status["Cap" + key], 16) for key in ("Inh", "Prm", "Eff", "Bnd", "Amb")):
        return 32
    node = os.lstat("/dev/kvm")
    if (node.st_mode != stat.S_IFCHR | 0o660 or node.st_rdev != os.makedev(10, 232)
            or node.st_uid != 0 or node.st_gid != gid):
        return 33
    try:
        fd = os.open("/dev/kvm", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except PermissionError:
        return 34
    except OSError:
        return 35
    try:
        if not os.path.samestat(node, os.fstat(fd)):
            return 33
        # Linux x86_64 的 KVM_GET_API_VERSION；没有创建虚拟机或写设备的操作。
        return 0 if fcntl.ioctl(fd, 0xAE00) == 12 else 37
    except OSError:
        return 36
    finally:
        os.close(fd)


def paused_machine():
    # 只用管道收发固定 QMP 请求。没有网络、磁盘、管理端口或启动 vCPU 的命令。
    requests = ("qmp_capabilities", "query-kvm", "query-status", "quit")
    messages = b"".join(json.dumps({"execute": op, "id": op}).encode() + b"\n" for op in requests)
    result = subprocess.run((
        "./tools/usr/bin/qemu-system-x86_64", "-S", "-no-user-config", "-nodefaults", "-no-reboot",
        "-machine", "q35", "-accel", "kvm", "-cpu", "host", "-m", "256M", "-smp", "1",
        "-display", "none", "-nic", "none", "-monitor", "none", "-serial", "none", "-qmp", "stdio",
        "-L", "./tools/usr/share/qemu", "-bios", "./tools/usr/share/seabios/bios-256k.bin",
        "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
    ), env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": "./tools/usr/lib/x86_64-linux-gnu"},
        input=messages, capture_output=True, close_fds=True, timeout=7)
    if result.returncode == 127:
        return 39
    if result.returncode or result.stderr:
        return 40
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    version = replies[0]["QMP"]["version"]["qemu"]
    if version != {"major": 8, "minor": 2, "micro": 2} or any("error" in msg for msg in replies):
        return 41
    responses = [msg for msg in replies if "return" in msg]
    if [msg.get("id") for msg in responses] != list(requests):
        return 41
    accel, status = responses[1]["return"], responses[2]["return"]
    if (accel.get("enabled") is not True or accel.get("present") is not True
            or status.get("running") is not False or status.get("status") != "prelaunch"):
        return 42
    return 0


if __name__ == "__main__":
    try:
        rc = check()
        if rc == 0 and sys.argv[1:] == ["qemu"]:
            rc = paused_machine()
    except Exception:
        rc = 38
    if rc == 0:
        print("KVM_QEMU_OK" if sys.argv[1:] == ["qemu"] else "KVM_PROCESS_OK")
    sys.exit(rc)
