"""只读查看 agent 用户服务组的 cgroup v2 快照。"""

from mmap import PAGESIZE
from pathlib import Path
from textwrap import fill


ROOT = Path("/sys/fs/cgroup")
GROUP = Path("user.slice/user-1000.slice/user@1000.service/agentapps.slice")
SERVICES = ("paseo.service", "debian13-agent-opencode.service", "magpie-windows-web.service")
MIB = 1024 * 1024
UNKNOWN = "缺失、不可读或异常"


def _read(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(4097)
        if len(data) <= 4096:
            return data.decode("ascii").strip()
    except (OSError, UnicodeError):
        pass
    return None


def _value(group: Path, name: str) -> int | str | None:
    text = _read(group / name)
    if text == "max" and name.endswith((".high", ".max")):
        return text
    if text and len(text) <= 20 and text.isdecimal():
        return int(text)
    return None


def _size(value: int | str | None, *, brief=False) -> str:
    if isinstance(value, int):
        if value % MIB == 0:
            return f"{value // MIB} MiB"
        detail = "" if brief else f"（{value} B）"
        return f"{value / MIB:.2f} MiB{detail}"
    return "max（本级不限）" if value == "max" else UNKNOWN


def _ancestors(group: Path) -> None:
    print("祖先约束（与同级服务共享预算）；memory 控制器向下委派情况：")
    parent = ROOT
    for part in GROUP.parts:
        control = _read(parent / "cgroup.subtree_control")
        state = UNKNOWN if control is None else ("已开启" if "memory" in control.split() else "未开启")
        print(f"  {parent.name} → {part}：{state}")
        if parent != ROOT:
            for name in ("memory.high", "memory.max", "memory.swap.max"):
                print(f"    {name}={_size(_value(parent, name))}")
        parent /= part
    controllers = _read(group / "cgroup.controllers")
    print("组可用控制器：")
    print(fill(controllers or "无", width=78) if controllers is not None else UNKNOWN)


def report(action: str, high: int, swap_mib: int, total_kib: int) -> None:
    group = ROOT / GROUP
    if action in ("limits", "top", "pressure"):
        print(f"cgroup v2 预期路径：\n{group}")
    if action == "limits":
        _ancestors(group)
    try:
        group.stat()
    except OSError:
        print("内存检查降级：agentapps.slice 缺失或不可见，请核对 cgroup v2 委派路径。")
        if action != "limits":
            print("核对内存设置：just -g memory " + ("limits" if action == "status" else "status"))
        return

    if action == "top":
        print("组内服务 memory.current（从高到低）：")
        rows = [(name, _value(group / name, "memory.current")) for name in SERVICES]
        for name, value in sorted(rows, key=lambda row: -1 if row[1] is None else row[1], reverse=True):
            print(f"  {name}：{_size(value, brief=True)}")
        return
    if action == "pressure":
        print("组内内存与 I/O 压力（PSI）及累计事件：")
        for name in ("memory.pressure", "io.pressure", "memory.events", "memory.swap.events"):
            print(f"{name}：")
            for line in (_read(group / name) or UNKNOWN).splitlines():
                print(fill(line, width=78) if len(line) > 78 else line)
        return

    show_current(action, high, swap_mib, total_kib,
                 soft=_value(group, "memory.high"), swap=_value(group, "memory.swap.max"),
                 used=_value(group, "memory.current") if action == "status" else None,
                 swap_used=_value(group, "memory.swap.current") if action == "status" else None,
                 hard=_value(group, "memory.max") if action == "limits" else None)


def show_current(action, high, swap_mib, total_kib, *, soft, swap, used=None, swap_used=None, hard=None):
    """按传入的字节快照显示当前值，与下次目标比对；不访问 cgroup。"""
    if action == "status":
        print(f"agentapps.slice 当前内存：{_size(used)}")
        print(f"Swap 用量：{_size(swap_used)}")
    expected = total_kib * 1024 * high // 100 if total_kib > 0 else None
    if action == "limits":
        print(f"目标：软限 {high}%（{_size(expected) if expected is not None else '容量未知'}）")
        print(f"本组硬限 memory.max：{_size(hard)}")
    issues = []
    if soft is None or swap is None:
        issues.append("检查降级，请核对控制器委派与交换接口")
    if expected is None:
        issues.append("MemTotal 未知，无法核对软限")
    elif soft is not None and (soft == "max" or abs(soft - expected) >= PAGESIZE):
        issues.append("软限不匹配")
    if swap is not None and swap != swap_mib * MIB:
        issues.append("Swap 上限不匹配")
    if action == "check" and not issues:
        return
    print(f"当前软限：{_size(soft)}")
    print(f"当前 Swap 上限：{_size(swap)}")
    for issue in issues:
        print(f"  {issue}。")
    if issues and action == "limits":
        print("  新偏好在用户管理器重载或启动后生效；若仍异常，请核对控制器委派。")
    elif issues:
        print("  核对内存设置：just -g memory " + ("status" if action == "check" else "limits"))
