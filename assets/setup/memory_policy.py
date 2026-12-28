"""实例应用组的预算、个人偏好和用户生成器。导入时不读取运行状态。"""

import fcntl
import json
import os
from pathlib import Path
import re
import sys


CONFIG = Path("/home/agent/.config/debian13-agent/memory.json")
MEMINFO = Path("/proc/meminfo")
FORMAT = "debian13-agent-memory-v1"
# 标称 8 GiB 允许 512 MiB 内核保留；按 KiB 直接比较，不取整到 GiB。
LARGE_KIB = (8 * 1024 - 512) * 1024
MAX_SWAP_MIB = 1024 * 1024


class UsageError(ValueError):
    """可直接显示给用户的固定参数说明。"""


def _read_capacity():
    fields = {}
    for line in MEMINFO.read_text(encoding="ascii").splitlines():
        if match := re.fullmatch(r"(MemTotal|SwapTotal):\s+([0-9]+) kB", line):
            fields[match[1]] = int(match[2])
    if fields.get("MemTotal"):
        return fields["MemTotal"], fields.get("SwapTotal")
    raise ValueError("无法确定 Linux 可见内存。")


def capacity():
    try:
        return _read_capacity()
    except (OSError, ValueError):
        print("无法读取 MemTotal，自动值降级为 60% 和 512M。", file=sys.stderr)
        return 0, None


def resolve(overrides, total_kib):
    high, swap = (80, 1024) if total_kib >= LARGE_KIB else (60, 512)
    return overrides.get("high", high), overrides.get("swap_mib", swap)


def update(overrides, action, args):
    if action in ("reset", "auto") and not args:
        return {}
    if action == "high" and len(args) == 1:
        value = args[0]
        if value.endswith(("%", "％")):
            raise UsageError("high 不带 %，例如 just -g memory high 75。")
        if re.fullmatch(r"0[0-9]+", value):
            raise UsageError("high 不能有前导零，例如 75。")
        if not re.fullmatch(r"[1-9][0-9]?|100", value):
            raise UsageError("high 只接受 1 到 100 的整数，例如 75。")
        return {**overrides, "high": int(value)}
    if action == "swap" and len(args) == 1:
        value = args[0]
        if value == "0":
            return {**overrides, "swap_mib": 0}
        if re.fullmatch(r"0[0-9]+[MGmg]?", value):
            raise UsageError("swap 不能有前导零，例如 256M。")
        if re.fullmatch(r"0[MGmg]", value):
            raise UsageError("禁用组内 Swap 请直接填 0，不带单位。")
        if not re.fullmatch(r"[1-9][0-9]*[MG]", value):
            raise UsageError("swap 请填 0 或正整数加大写 M 或 G，例如 256M 或 1G。")
        if len(value) - 1 <= len(str(MAX_SWAP_MIB)):
            mib = int(value[:-1]) * (1024 if value[-1] == "G" else 1)
            if mib <= MAX_SWAP_MIB:
                return {**overrides, "swap_mib": mib}
        raise UsageError("swap 上限为 1048576M（1024G）。")
    raise UsageError("参数数量或操作不正确，请运行 just -g memory 查看用法。")


def show_target(values, total_kib, swap_kib):
    """正式命令与演练共用；只使用调用方提供的容量和偏好。"""
    high, swap = resolve(values, total_kib)
    print(f"下次应用：软阈值 {high}%，交换上限 {swap} MiB")
    high_mode = "自定义" if "high" in values else "自动"
    swap_mode = "自定义" if "swap_mib" in values else "自动"
    print(f"用户管理器下次启动或重载时应用（high {high_mode}，swap {swap_mode}）。")
    visible = f"{total_kib / 1024:.1f} MiB" if total_kib else "未知"
    available = f"{swap_kib / 1024:.1f} MiB" if swap_kib is not None else "未知"
    print(f"Linux 可见内存 {visible}，Swap 总量 {available}。")
    print("上限不会创建 Swap 或预留空间，实际受总量、祖先限制和共享占用约束。")


def show_saved(values, total_kib, swap_kib, *, simulated=False):
    print("OK  已保存个人偏好。" if values else "OK  已恢复自动模式。")
    show_target(values, total_kib, swap_kib)
    print("设置过低可能导致反复读盘或提前耗尽内存。用 just -g memory status 核对。")
    scope = "【模拟】仅更新本轮内存" if simulated else "仅更新本实例偏好"
    print(f"RESULT {scope}，未重启或重载，未创建临时工作区。")


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("内存偏好字段重复。")
    return dict(pairs)


def _decode(before):
    if before is None:
        return {}
    values = json.loads(before[0], object_pairs_hook=_unique)
    if (not isinstance(values, dict) or values.pop("format", None) != FORMAT
            or values.keys() - {"high", "swap_mib"}
            or any(type(v) is not int for v in values.values())
            or not 1 <= values.get("high", 60) <= 100
            or not 0 <= values.get("swap_mib", 512) <= MAX_SWAP_MIB):
        raise ValueError("非本工具的有效内存偏好。")
    return values


def preferences():
    import managed
    return _decode(managed._read(CONFIG, limit=1024))


def save(action, args):
    import managed
    # 无效参数在访问配置目录前就拒绝。目录锁只串行化本工具的写入，启动读取永不等锁。
    update({}, action, args)
    print(f"START 保存本实例应用组偏好：\n{CONFIG}")
    with managed._directory(CONFIG.parent, create=True) as parent:
        fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = managed._read(CONFIG, limit=1024)
        values = update(_decode(before), action, args)
        data = (json.dumps({"format": FORMAT, **values}, sort_keys=True) + "\n").encode()
        after = (data, 0o600) if values else None
        if before != after:
            managed._replace(CONFIG, before, after, limit=1024, exclusive=before is None)
    return values


def generate(normal_dir):
    """只写 systemd 传入的普通优先级临时目录，不调用用户总线。"""
    if os.getuid() != 1000 or os.geteuid() != 1000:
        return
    try:
        values = preferences()
    except (OSError, ValueError, RecursionError):
        print("内存偏好不可用，保留原文件并采用自动模式。", file=sys.stderr)
        values = {}
    total, _ = capacity()
    high, swap = resolve(values, total)
    target = Path(normal_dir) / "agentapps.slice.d"
    target.mkdir(exist_ok=True)
    with (target / "00-debian13-agent.conf").open("x", encoding="ascii") as stream:
        stream.write(f"[Slice]\nMemoryHigh={high}%\nMemorySwapMax={swap}M\n")


def main(argv):
    if os.getuid() != 1000 or os.geteuid() != 1000:
        raise PermissionError("请使用本实例的 agent 账号。")
    if not argv:
        raise UsageError("请运行 just -g memory 查看用法。")
    action, *args = argv
    writing = action in ("high", "swap", "reset", "auto")
    if not writing and (args or action not in ("status", "limits", "top", "pressure", "check")):
        raise UsageError("未知操作或参数多余，请运行 just -g memory 查看用法。")
    total, swap_total = (0, None) if action in ("top", "pressure") else capacity()
    if writing:
        values = save(action, args)
        show_saved(values, total, swap_total)
        return
    try:
        values = preferences()
    except (OSError, ValueError, RecursionError):
        print("内存偏好异常，原文件未动。以下按自动模式估算。")
        if action == "check":
            print("请用 just -g memory status 核对。")
        values = {}
    high, swap = resolve(values, total)
    from memory_report import report
    report(action, high, swap, total)
    if action in ("status", "limits"):
        show_target(values, total, swap_total)
