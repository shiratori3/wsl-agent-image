"""离线拼接 Windows 部署向导，不执行 PowerShell。"""

import argparse
import codecs
import hashlib
import os
from pathlib import Path
import re
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets/windows/prepare-wsl"
OUTPUT = ROOT / "Prepare-WSL.ps1"
PACKAGES = ROOT / "files/packages.json"
TOKEN = b"@PACKAGES_SHA256@"

# 顺序也是交付协议的一部分。固定文件名和首函数，拒绝目录扫描引入的意外代码。
PARTS = (
    ("01-parameters.ps1", None),
    ("02-console.ps1", "Format-WslDetail"),
    ("03-packages.ps1", "Test-WslAdministrator"),
    ("04-elevation.ps1", "New-WslToastHelper"),
    ("05-diagnostics.ps1", "Get-WslVirtualization"),
    ("06-resources.ps1", "Test-WslConfigEntry"),
    ("07-upgrade.ps1", "Get-WslUpgradePayload"),
    ("08-tools.ps1", "Read-WslTool"),
    ("09-zed.ps1", "Assert-WslZedPath"),
    ("10-zed-server.ps1", "Get-WslZedServerScript"),
    ("11-clients.ps1", "Get-WslNativeClientPath"),
    ("12-install.ps1", "Read-WslInstallPlan"),
    ("13-dashboard.ps1", "Get-WslDashboardPackage"),
    ("14-dashboard-focus.ps1", "New-WslDashboardFocusCommand"),
    ("15-menu.ps1", "Invoke-WslPreview"),
    ("16-entry.ps1", None),
)


def regular(path):
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError(f"需要仓库内无链接的普通文件：{path}")
    return path.read_bytes()


def assemble():
    if SOURCE.resolve() != SOURCE or SOURCE.is_symlink():
        raise ValueError("模块目录不能经过链接")
    expected = [name for name, _ in PARTS]
    actual = sorted(p.name for p in SOURCE.iterdir())
    if actual != expected:
        raise ValueError(f"模块缺失、多余或顺序不符：{sorted(set(actual) ^ set(expected))}")

    chunks = []
    for name, first in PARTS:
        data = regular(SOURCE / name)
        data.decode("utf-8")
        if b"\r" in data or b"\0" in data or not data.endswith(b"\n"):
            raise ValueError(f"{name} 必须是使用 LF 结尾的文本")
        body = data.removeprefix(codecs.BOM_UTF8) if not chunks else data
        if codecs.BOM_UTF8 in body or (not chunks and body == data):
            raise ValueError(f"{name} 的 UTF-8 BOM 位置错误")
        match = re.search(rb"^function ([\w-]+)", body, re.MULTILINE)
        if first and (not match or match[1] != first.encode()):
            raise ValueError(f"{name} 的首函数应为 {first}")
        chunks.append(data)

    script = b"\n".join(chunks)
    if script.count(TOKEN) != 1 or b"$expectedPackagesHash = '@PACKAGES_SHA256@'" not in script:
        raise ValueError("安装包清单绑定占位符缺失或重复")
    return script.replace(TOKEN, hashlib.sha256(regular(PACKAGES)).hexdigest().encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="只读比较模块与根目录单脚本")
    action.add_argument("--write", action="store_true", help="从模块重新生成根目录单脚本")
    args = parser.parse_args()
    try:
        data = assemble()
        current = regular(OUTPUT) if os.path.lexists(OUTPUT) else None
        if current != data:
            if args.check:
                raise ValueError("Prepare-WSL.ps1 与模块不一致，请复核后用 --write 同步")
            tmp = tempfile.NamedTemporaryFile(dir=ROOT, prefix=".prepare-wsl-", delete=False)
            path = Path(tmp.name)
            try:
                with tmp:
                    tmp.write(data)
                path.chmod(0o644)
                path.replace(OUTPUT)
            finally:
                path.unlink(missing_ok=True)
        print(f"OK {OUTPUT.name} SHA-256={hashlib.sha256(data).hexdigest()}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
