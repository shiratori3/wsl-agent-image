"""一次性非 root 进程：只按指定阶段核对设备、暂停态空机或一台断网客体。"""

import fcntl
import grp
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import time


QEMU_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": "./tools/usr/lib/x86_64-linux-gnu"}
QEMU = (
    "./tools/usr/bin/qemu-system-x86_64", "-no-user-config", "-nodefaults", "-no-reboot",
    "-machine", "q35", "-accel", "kvm", "-cpu", "host", "-display", "none", "-nic", "none",
    "-monitor", "none", "-qmp", "stdio", "-L", "./tools/usr/share/qemu",
    "-bios", "./tools/usr/share/seabios/bios-256k.bin",
    "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
)
CMDLINE = (
    "boot=live live-media=/dev/sr0 nopersistence noeject console=tty0 panic=1 "
    "systemd.mask=live-config.service systemd.getty_auto=no systemd.swap=no "
    "systemd.mount-extra=/dev/disk/by-id/virtio-pilot-input:/mnt/pilot:ext4:ro,noload,nodev,nosuid,exec "
    "systemd.run=/mnt/pilot/guest.sh systemd.run_success_action=poweroff systemd.run_failure_action=poweroff"
)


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
    result = subprocess.run(QEMU + ("-S", "-m", "256M", "-smp", "1", "-serial", "none"),
                            env=QEMU_ENV, input=messages, capture_output=True, close_fds=True, timeout=7)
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


def live_command(fd):
    return QEMU + (
        "-m", "12G", "-smp", "4", "-device", "VGA,romfile=./tools/usr/share/seabios/vgabios-stdvga.bin",
        "-serial", "file:/dev/stderr",
        "-kernel", "kernel", "-initrd", "initrd", "-append", CMDLINE,
        "-drive", "if=none,id=cd,file=live.iso,format=raw,media=cdrom,readonly=on",
        "-device", "ide-cd,bus=ide.0,drive=cd",
        "-drive", "if=none,id=src,file=input.raw,format=raw,readonly=on",
        "-device", "virtio-blk-pci,drive=src,serial=pilot-input",
        # 旧式 -drive 默认先请求只读句柄，而 fdset 按访问模式精确匹配。
        # 明确只使用已传入的 O_RDWR 普通文件，绝不通过路径重新打开宿主文件。
        "-add-fd", f"fd={fd},set=1",
        "-blockdev", "driver=file,node-name=retfile,filename=/dev/fdset/1,read-only=off,auto-read-only=off",
        "-blockdev", "driver=raw,node-name=out,file=retfile,read-only=off,auto-read-only=off",
        "-device", "virtio-blk-pci,drive=out,serial=pilot-return",
    )


def live_result(result, stage="baseline"):
    if stage not in ("baseline", "core"):
        raise ValueError
    if result.returncode:
        # 原文可能混有串口数据。只按固定命令中已有的参数名和固定错误分类，禁止捕获任意子串。
        error = result.stderr.lower()
        targets = ((b"/dev/fdset/", "return"), (b"-add-fd", "fd"), (b"input.raw", "input"),
                   (b"live.iso", "iso"), (b"ide-cd", "cd"), (b"vgabios", "vga"),
                   (b"/dev/stderr", "serial"), (b"chardev", "char"), (b"linuxboot", "rom"),
                   (b"kernel", "kernel"), (b"initrd", "initrd"), (b"bios", "bios"),
                   (b"virtio-blk", "virtio"), (b"memory", "ram"), (b"/dev/kvm", "kvm"), (b"kvm:", "kvm"))
        reasons = ((b"permission denied", "denied"), (b"operation not permitted", "eperm"),
                   (b"no such file", "missing"), (b"not found", "missing"), (b"could not load", "load"),
                   (b"invalid", "invalid"), (b"not supported", "unsupported"), (b"lock", "lock"),
                   (b"read-only", "readonly"), (b"could not open", "open"), (b"failed", "failed"))
        target = next((name for marker, name in targets if marker in error), "other")
        reason = next((name for marker, name in reasons if marker in error), "other")
        return f"KVM_LIVE ERROR qemu_{result.returncode}_{target}_{reason}"
    events = [json.loads(line) for line in result.stdout.splitlines()]
    replies = [m["return"] for m in events if "return" in m]
    shutdown = [m["data"] for m in events if m.get("event") == "SHUTDOWN"]
    if (any("error" in m for m in events) or replies != [{}, {"enabled": True, "present": True}]
            or shutdown != [{"guest": True, "reason": "guest-shutdown"}]):
        return "KVM_LIVE ERROR shutdown"
    if not re.fullmatch(rb"KVM_LIVE (?:OK " + stage.encode() + rb" [1-9][0-9]{0,9} [0-9a-f]{64}|"
                        rb"ERROR (?:platform|media|recipe|version|workspace|base|summary|build|archive|write|internal|"
                        rb"browser(?:_8[0-9])?))\n",
                        result.stderr):
        return "KVM_LIVE ERROR serial"
    return result.stderr.decode("ascii").strip()


def bounded_run(args, commands, fd):
    # 分开限制 QMP 和客体串口；未通过协议检查的原文绝不发送至工作流。
    deadline = time.monotonic() + 1440
    with subprocess.Popen(args, env=QEMU_ENV, stdin=commands, pass_fds=(fd,),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            data = [bytearray(), bytearray()]
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ, (0, 65536))
                selector.register(proc.stderr, selectors.EVENT_READ, (1, 4096))
                while selector.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise subprocess.TimeoutExpired(args, 1440)
                    for key, _ in selector.select(left):
                        index, limit = key.data
                        chunk = os.read(key.fd, min(4096, limit + 1 - len(data[index])))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        data[index].extend(chunk)
                        if len(data[index]) > limit:
                            raise ValueError
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
            return subprocess.CompletedProcess(args, code, bytes(data[0]), bytes(data[1]))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def live(stage):
    disk = os.fstat(1)
    if (not stat.S_ISREG(disk.st_mode) or disk.st_size != 2 << 30 or disk.st_nlink != 1
            or fcntl.fcntl(1, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR):
        return "KVM_LIVE ERROR identity"
    with os.fdopen(os.dup(1), "r+b", buffering=0) as output:
        # 保留写端直到退出，持续接收 QMP 的关机事件；客体串口与控制管道不同。
        read, write = os.pipe()
        with os.fdopen(read, "rb") as commands, os.fdopen(write, "wb", buffering=0) as writer:
            writer.write(b'{"execute":"qmp_capabilities"}\n{"execute":"query-kvm"}\n')
            result = bounded_run(live_command(output.fileno()), commands, output.fileno())
        os.fsync(output.fileno())
    return live_result(result, stage)


if __name__ == "__main__":
    if sys.argv[1:] in (["baseline"], ["core"]):
        try:
            message = live(sys.argv[1]) if check() == 0 else "KVM_LIVE ERROR identity"
        except subprocess.TimeoutExpired:
            message = "KVM_LIVE ERROR timeout"
        except Exception:
            message = "KVM_LIVE ERROR internal"
        print(message, file=sys.stderr)
        sys.exit(0 if message.startswith("KVM_LIVE OK ") else 1)
    try:
        rc = check()
        if rc == 0 and sys.argv[1:] == ["qemu"]:
            rc = paused_machine()
    except Exception:
        rc = 38
    if rc == 0:
        print("KVM_QEMU_OK" if sys.argv[1:] == ["qemu"] else "KVM_PROCESS_OK")
    sys.exit(rc)
