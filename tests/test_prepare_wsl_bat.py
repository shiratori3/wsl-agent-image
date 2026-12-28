"""离线检查 BAT 启动边界；不运行 Windows 程序。"""

from pathlib import Path
import unittest


class PrepareWslBatTests(unittest.TestCase):
    def test_launch_adjacent_script_and_preserve_exit_code(self):
        shim = Path(__file__).resolve().parents[1] / "Prepare-WSL.bat"
        data = shim.read_bytes()
        self.assertEqual(data, b"\r\n".join(data.splitlines()) + b"\r\n")
        lines = [line for line in data.decode("ascii").splitlines() if line]
        self.assertIn("setlocal EnableExtensions DisableDelayedExpansion", lines)
        self.assertIn('set "ERRORLEVEL="', lines)
        for folder in ("System32", "Sysnative"):
            host = rf"%SystemRoot%\{folder}\WindowsPowerShell\v1.0\powershell.exe"
            self.assertIn(f'set "PS={host}"', " ".join(lines[:-3]))
        # 启动与取码必须在独立行，不能经过 start、额外暂停或策略写入。
        self.assertEqual(lines[-3:], [
            '"%PS%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Prepare-WSL.ps1" %*',
            'set "RC=%ERRORLEVEL%"',
            'endlocal & exit /b %RC%',
        ])
        self.assertNotRegex(" ".join(lines).lower(), r"\b(?:pause|set-executionpolicy|runas|start)\b")
