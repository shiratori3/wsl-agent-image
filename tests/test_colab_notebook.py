"""离线执行表单、预检分支与 ZIP 导出；不启动云端或下载附件。"""

import ast
import hashlib
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
NAME = "notebooks/build-debian-wsl.ipynb"
BOOK = json.loads((ROOT / NAME).read_bytes())
CELLS = {item["id"]: "".join(item["source"]) for item in BOOK["cells"]}


class NotebookTests(unittest.TestCase):
    def setUp(self):
        self.ns = {}
        exec(CELLS["options"], self.ns)
        code, end = CELLS["build"].rsplit("result = build()", 1)
        self.assertFalse(end.strip())
        exec(code, self.ns)

    def test_clean_notebook_and_links(self):
        self.assertEqual((BOOK["nbformat"], BOOK["nbformat_minor"]), (4, 5))
        self.assertEqual(len(BOOK["cells"]), len(CELLS))
        for cell in BOOK["cells"]:
            self.assertRegex(cell["id"], r"^[a-zA-Z0-9_-]{1,64}$")
            self.assertEqual(cell["metadata"], {"id": cell["id"]})
            if cell["cell_type"] == "code":
                self.assertEqual(cell["outputs"], [])
                self.assertIsNone(cell["execution_count"])
                compile(CELLS[cell["id"]], NAME, "exec")
            else:
                self.assertEqual(cell["cell_type"], "markdown")
        self.assertNotRegex(json.dumps(BOOK), r"gh[pousr]_|github_pat_|(?i:bearer |oauth|authorization:|getpass)")
        for path in ("README.md", "docs/maintainers/PUBLIC-CORE.md"):
            link = "https://colab.research.google.com/github/shiratori3/wsl-agent-image/blob/main/" + NAME
            self.assertIn("[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)]"
                          f"({link})", (ROOT / path).read_text())

    def test_form_and_landlock(self):
        defaults = {node.targets[0].id: ast.literal_eval(node.value) for node in ast.parse(CELLS["options"]).body}
        self.assertEqual(defaults, dict(PROFILE="agent", INCLUDE_WINDOWS_ASSETS=False, OUTPUT_MODE="download",
                                       VERIFY_OUTPUT=True, ALLOW_NO_LANDLOCK_FOR_FULL=False))
        self.assertEqual(len(re.findall(r"^\w+ = .+ #@param ", CELLS["options"], re.M)), len(defaults))
        opts = self.ns["options"]
        for abi in (-1, 0, 5):
            with self.assertRaisesRegex(RuntimeError, "Landlock"):
                opts("full", True, True, False, abi)
            self.assertIn("--allow-no-landlock", opts("full", False, True, True, abi))
        self.assertEqual(opts("full", False, True, False, 6), ["--profile", "full"])
        self.assertEqual(opts("agent", True, True, True, -1), ["--profile", "agent", "--include-windows-assets"])
        with self.assertRaises(ValueError):
            opts("ubuntu", False, True, False, 6)

    def test_preflight_refuses_drive_busy_uid_and_low_disk(self):
        root = Mock()
        root.is_dir.return_value = True
        root.stat.return_value = SimpleNamespace(st_uid=0, st_mode=0o755)
        drive = Mock()
        root.__truediv__ = Mock(return_value=drive)
        self.ns["CONTENT"] = root
        with patch("os.getuid", return_value=0), patch("shutil.which", return_value="/bin/tool"), \
                patch.object(Path, "read_text", return_value=""), patch.object(Path, "is_file", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Drive"):
                self.ns["preflight"]()
            drive.exists.return_value = False
            with patch.object(Path, "glob", return_value=[Mock(stat=lambda: SimpleNamespace(st_uid=1001))]), \
                    self.assertRaisesRegex(RuntimeError, "进程"):
                self.ns["preflight"]()
            with patch.object(Path, "glob", return_value=[]), patch("shutil.disk_usage", return_value=Mock(free=0)), \
                    self.assertRaisesRegex(RuntimeError, "空间"):
                self.ns["preflight"]()

    def test_drive_retry(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp) as work:
            dest = Path(work) / "drive/MyDrive"
            dest.mkdir(parents=True)
            archive, sums = Path(work) / "output.zip", Path(work) / "SHA256SUMS"
            archive.write_bytes(b"example")
            sums.write_text(hashlib.sha256(archive.read_bytes()).hexdigest())
            drive = Mock()
            self.ns.update(CONTENT=Path(work), result=(archive, sums), check_idle=Mock(), OUTPUT_MODE="drive")
            with patch.dict(sys.modules, {"google.colab": SimpleNamespace(drive=drive, files=Mock())}):
                with patch("shutil.copyfile", side_effect=OSError), self.assertRaises(OSError):
                    exec(CELLS["save"], self.ns)
                exec(CELLS["save"], self.ns)
            self.assertEqual(len(list(dest.iterdir())), 2)
            drive.flush_and_unmount.assert_called_once()

    def test_isolated_run_and_zip(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp) as work:
            self.ns.update(CONTENT=Path(work), preflight=lambda: ["--profile", "agent"], check_idle=Mock())
            run = subprocess.run

            def fake(cmd, **kw):
                self.assertEqual((kw["user"], kw["group"], kw["extra_groups"], kw["umask"]), (1001, 1001, (), 0o077))
                self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0")
                self.assertNotIn("GH_TOKEN", kw["env"])
                if cmd[0] == "git":
                    if "clone" in cmd:
                        self.assertIn("https://github.com/shiratori3/wsl-agent-image.git", cmd)
                        (kw["cwd"] / "repo/lib").mkdir(parents=True)
                        shutil.copyfile(ROOT / "lib/windows_assets.py", kw["cwd"] / "repo/lib/windows_assets.py")
                        self.assertEqual(kw["cwd"].stat().st_mode & 0o777, 0o700)
                    return Mock(stdout=b"a" * 40)
                if "-c" in cmd:
                    if "os.O_DIRECTORY" in cmd[3]:
                        self.assertEqual(kw["cwd"].parent.stat().st_mode & 0o777, 0o750)
                        return run(cmd, cwd=kw["cwd"], check=True)
                    cmd[3] = cmd[3].replace("'lib/windows_assets.py'", repr(str(ROOT / "lib/windows_assets.py")))
                    bad = run(cmd[:-1] + ["15"], cwd=kw["cwd"], capture_output=True)
                    self.assertNotEqual(bad.returncode, 0)
                    self.assertFalse(bad.stdout)
                    return run(cmd, cwd=kw["cwd"], stdout=kw["stdout"], check=True)
                self.assertEqual(cmd, [sys.executable, "-IBS", "scripts/colab_build.py", "--profile", "agent"])
                delivery = kw["cwd"] / ".tmp/colab/delivery/files"
                delivery.mkdir(parents=True)
                (delivery / "debian13-agent.tar.gz").write_bytes(b"test")
                runpy.run_path(str(ROOT / "image.py"), init_globals={"PROFILE": "agent"})["write_delivery"](delivery.parent)

            with patch("os.chown") as owner, patch.object(subprocess, "run", side_effect=fake):
                archive, sums = self.ns["build"]()
            self.assertEqual(owner.call_args.args[1:], (1001, 1001))
            self.assertEqual(owner.call_args_list[0].args[1:], (0, 1001))
            with zipfile.ZipFile(archive) as package:
                self.assertEqual(len(package.namelist()), 10)
                self.assertEqual(package.read("files/debian13-agent.tar.gz"), b"test")
            self.assertEqual(sums.read_text(), f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
