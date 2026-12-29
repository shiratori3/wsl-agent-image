"""只在一次性非 root 进程核对设备访问和 API 版本，不创建 VM 或 vCPU。"""

import fcntl
import grp
import os
from pathlib import Path
import stat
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


if __name__ == "__main__":
    try:
        rc = check()
    except Exception:
        rc = 38
    if rc == 0:
        print("KVM_PROCESS_OK")
    sys.exit(rc)
