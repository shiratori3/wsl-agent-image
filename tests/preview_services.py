"""离线预览真实帮助脚本的服务摘要和页脚，不启动实例。"""

import hashlib
from pathlib import Path
import subprocess


_HELP = Path(__file__).resolve().parents[1] / "assets/base/debian13-agent-help"
_OPTIONS = (
    ["--services"], ["--services", "--wait"], ["--panel-summary"],
    ["--footer"], ["--panel-footer"], ["--login"],
)
_MODES = ("none", "windows", "panel", "mihomo", "standby")

# PATH 无法阻止绝对路径和 Bash 的 /dev/tcp。只执行审阅过的摘要部分；
# 更新摘要前先复核全部外部调用与重定向，再同步此摘要值。
_REVIEWED_SHA256 = "cbb8d873d5ddf5b0a6c20f753134b133afe372490cb4dd161e0c9487f3a43a62"
_STUBS = r"""
python3() {
  case "$4" in
    summary) printf '%s\n' "$PREVIEW_MODE" ;;
    ui-check) [[ $PREVIEW_FAILED == no ]] ;;
    secret) printf '%s\n' 'Zashboard 密钥：DEMO-ZASHBOARD-KEY' ;;
  esac
}
timeout() {
  case "$2" in
    systemctl)
      if [[ $5 == mihomo.service && $PREVIEW_FAILED == yes ]]; then
        printf '%s\n' failed
      else
        printf '%s\n' active
      fi ;;
    bash) return 0 ;;
    /usr/local/bin/debian13-agent-memory)
      [[ $# == 3 && $1 == 2 && $3 == check ]] || return 1 ;;
  esac
}
sleep() { SECONDS=$deadline; }
"""


def show(args: list[str], mode: str, *, failed: bool = False, panel_key="DEMO-ZASHBOARD-KEY") -> int:
    """将摘要写入标准输出，保留生产脚本的等待结果和仅面板模式语义。"""
    if args not in _OPTIONS or mode not in _MODES:
        raise ValueError("不支持的服务预览参数或代理模式")
    source, marker, _ = _HELP.read_bytes().partition(b"if (( $# != 0 )); then\n")
    if not marker or hashlib.sha256(source).hexdigest() != _REVIEWED_SHA256:
        raise RuntimeError("debian13-agent-help 已变化，请复核 preview_services.py 的离线替身和摘要值")
    script = source.decode("utf-8").replace("/usr/bin/python3", "python3")
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", _STUBS + script, _HELP.name, *args],
        env={"PATH": "/dev/null", "PREVIEW_MODE": mode, "PREVIEW_FAILED": "yes" if failed else "no"},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8", timeout=3,
    )
    # 只在输出端替换演示编号，绝不把输入拼入 Bash 脚本或传给子进程。
    print(result.stdout.replace("DEMO-ZASHBOARD-KEY", panel_key), end="", flush=True)
    return result.returncode
