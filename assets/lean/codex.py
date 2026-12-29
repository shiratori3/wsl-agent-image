"""仅发布已验证的独立离线客户端，不替换用户已有的命令。"""

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile


SOURCE = Path("/usr/local/share/debian13-agent/optional/codex")
BIN = Path("/home/agent/.local/bin")
SHA256 = "@SHA256@"


def install():
    if not os.getuid() == os.geteuid() == 1000:
        raise PermissionError("请以普通用户 agent 运行")
    if SOURCE.is_symlink() or not SOURCE.is_file() or BIN.resolve() != BIN:
        raise ValueError("离线制品或目标目录不是预期路径")
    with tempfile.TemporaryDirectory(dir=BIN) as tmp:
        candidate = Path(tmp) / "codex"
        shutil.copyfile(SOURCE, candidate)
        with candidate.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                raise ValueError("制品不是 ELF 文件")
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
                raise ValueError("制品摘要不符")
        candidate.chmod(0o755)
        os.link(candidate, BIN / "codex")
    print("已安装 ~/.local/bin/codex。")


if __name__ == "__main__":
    try:
        install()
    except (OSError, ValueError) as exc:
        sys.exit(f"离线安装失败，不覆盖已有命令：{exc}")
