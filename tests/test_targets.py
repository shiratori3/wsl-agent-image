"""发行版选择、私有模板装配与 Windows 产品边界的离线联调。"""

import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
TARGETS = runpy.run_path(str(PROJECT / "lib/targets.py"))
UBUNTU = "ubuntu-24.04"


class TargetTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-targets.")))

    def cli(self, *args):
        return subprocess.run(["bash", PROJECT / "build.sh", *args], cwd=self.root, capture_output=True, text=True,
                              timeout=10, env={"AGENT_DISTRO": UBUNTU, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def test_distro_selection_and_missing_inputs(self):
        default = self.cli("--check-target")
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertEqual(default.stdout, self.cli("--distro", "debian-13", "--check-target").stdout)
        self.assertIn("产品=Debian13-Agent", default.stdout)
        self.assertIn("预装 Chromium 和沙箱", default.stdout)
        self.assertNotIn("ubuntu", default.stdout)
        self.assertNotEqual(self.cli("--distro", "ubuntu", "--check-target").returncode, 0)
        for args in (("--check-target",), ("--check-target", "--full")):
            result = self.cli("--distro", UBUNTU, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("产品=Ubuntu2404-Agent", result.stdout)
            self.assertIn("files/ubuntu2404-agent.tar.gz", result.stdout)
            self.assertNotIn("debian13-agent", result.stdout)
            self.assertIn("Canonical ubuntu-24.04.5-wsl-amd64.wsl", result.stdout)
            self.assertIn("system.ubuntu-24.04.lock", result.stdout)
            self.assertIn("Windows Chrome 手动调试（F12）", result.stdout)
            self.assertIn("保留 WSLg", result.stdout)
            self.assertIn("just 1.60.0、dust 1.2.8", result.stdout)
            self.assertNotIn("Chromium", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_ubuntu_locked_only_and_no_debian_fallback(self):
        opts = ("--distro", UBUNTU, "--inputs", ".", "--rootfs", "out")
        wrong = ("--base", "base.wsl", "--base-sha256", "0" * 64)
        for args, error in (((), "仅允许锁定"), (("--locked-system",), "仅允许锁定"),
                            (("--locked-system", *wrong), "原版 ubuntu-24.04"),
                            (("--locked-system", *wrong, "--system-cache", "."), "不能混用滚动")):
            result = self.cli(*opts, *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        inputs = runpy.run_path(str(PROJECT / "lib/reproduce.py"))
        self.assertEqual(inputs["locked_target"](UBUNTU)["lock"], "system.ubuntu-24.04.lock")
        for base, digest in (("Debian.wsl", TARGETS["NOBLE_SHA256"]), (TARGETS["NOBLE_BASE"], "0" * 64)):
            with self.assertRaisesRegex(ValueError, "Canonical Noble"):
                inputs["build"](self.root, self.root, base, digest, UBUNTU)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_full_rejects_bound_single_msi_for_both_products(self):
        project = self.root / "project"
        shutil.copytree(PROJECT, project, ignore=shutil.ignore_patterns(".tmp", ".git", "__pycache__"))
        manifest = project / "files/packages.json"
        script = project / "Prepare-WSL.ps1"
        original = manifest.read_bytes()
        data = json.loads(original)
        data["wsl"] = [item for item in data["wsl"] if item["default"]]
        raw = json.dumps(data).encode()
        manifest.write_bytes(raw)
        script.write_bytes(script.read_bytes().replace(hashlib.sha256(original).hexdigest().encode(),
                                                       hashlib.sha256(raw).hexdigest().encode()))
        for distro in ("debian-13", UBUNTU):
            for full in (False, True):
                with self.subTest(distro=distro, full=full):
                    args = ["bash", project / "build.sh", "--distro", distro, "--check-target"]
                    result = subprocess.run(args + (["--full"] if full else []), capture_output=True, text=True)
                    if full:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("恰好两个 WSL 版本", result.stderr)
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run(["bash", "-c", 'docker() { exit 99; }; source "$1"; shift; main "$@"',
                                     "test", project / "build.sh", "--distro", distro,
                                     "--reproduce-full", self.root / "out"], capture_output=True,
                                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, text=True)
            self.assertIn("恰好两个 WSL 版本", result.stderr)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.root / "out").exists())

    def test_noble_package_origins_and_pins(self):
        rows = TARGETS["system_lock"](UBUNTU)
        names = set()
        downloads = 0
        for line in rows:
            name, version, arch, mark, digest, url = line.split()
            self.assertNotIn(name, names)
            names.add(name)
            self.assertIn(mark, ("auto", "manual"))
            self.assertIn(arch, ("amd64", "all"))
            self.assertTrue(version)
            if digest == "-":
                self.assertEqual(url, "-")
                continue
            downloads += 1
            self.assertRegex(digest, r"^[a-f0-9]{64}$")
            self.assertRegex(url, r"^https://(?:(?:archive\.ubuntu\.com/ubuntu|"
                                  r"snapshot\.ubuntu\.com/ubuntu/20261224T000000Z)/pool/(?:main|universe)/|"
                                  r"download\.docker\.com/linux/ubuntu/dists/noble/pool/stable/amd64/).+\.deb$")
        self.assertEqual((len(names), downloads), (554, 214))
        self.assertTrue({"docker-ce", "ubuntu-keyring", "zsh", "python3-bcrypt", "libatomic1"} <= names)
        self.assertFalse({"chromium", "chromium-common", "chromium-sandbox", "chromium-browser",
                          "just", "du-dust", "openssh-server"} & names)
        lib = self.root / "lib"
        lib.mkdir()
        (lib / "system.ubuntu-24.04.lock").write_bytes((PROJECT / "lib/system.lock").read_bytes())
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            TARGETS["system_lock"](UBUNTU, directory=lib)

    def test_verify_cache_is_read_only_and_target_specific(self):
        self.assertNotEqual(self.cli("--verify-cache", self.root).returncode, 0)
        result = self.cli("--distro", UBUNTU, "--verify-cache", self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive.gpg", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_noble_cache_rejects_wrong_hash_and_signature(self):
        cache = runpy.run_path(str(PROJECT / "lib/noble_cache.py"))
        file = self.root / "fixture"
        file.write_bytes(b"test")
        digest = hashlib.sha256(b"test").hexdigest()
        self.assertEqual(cache["checked"](file, digest), file)
        file.write_bytes(b"altered")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            cache["checked"](file, digest)
        status = "[GNUPG:] VALIDSIG SUBKEY 2026-12-24 0 0 4 0 1 10 01 PRIMARY\n"
        for code, key in [(1, "PRIMARY"), (0, "OTHER")]:
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], code, status)):
                with self.assertRaisesRegex(ValueError, "指纹"):
                    cache["signature"](file, key, file)
        stream = io.BytesIO(b"Package: a\n Description: x\nVersion: 1\n\nPackage: b\nVersion: 2")
        self.assertEqual(list(cache["records"](stream)), [{"Package": "a", "Version": "1"},
                                                          {"Package": "b", "Version": "2"}])

    def test_stage_and_team_agree(self):
        work = self.root / ".debian13-agent-build.fixture/rootfs/tmp/debian13-agent-build"
        work.mkdir(parents=True)
        (work / "base.sh").touch()
        for name in ("base", "apps"):
            shutil.copytree(PROJECT / "assets" / name, work / "assets" / name)
        lock = work / TARGETS["target"](UBUNTU)["lock"]
        lock.write_bytes((PROJECT / "lib/system.lock").read_bytes())
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            TARGETS["stage"](work)
        lock.write_bytes((PROJECT / "lib" / lock.name).read_bytes())
        TARGETS["stage"](work)
        team = runpy.run_path(str(PROJECT / "lib/team.py"), init_globals={"DISTRO": UBUNTU})
        payload = team["payload"]()
        for name, path in (
                ("base/zshrc", "home/agent/.zshrc"),
                ("base/ubuntu2404-agent-terminal", "usr/local/bin/ubuntu2404-agent-terminal"),
                ("base/ubuntu2404-agent-help", "usr/local/bin/ubuntu2404-agent-help"),
                ("apps/paseo.service", "home/agent/.config/systemd/user/paseo.service"),
                ("apps/magpie-windows-web.service", "home/agent/.config/systemd/user/magpie-windows-web.service")):
            self.assertEqual((work / "assets" / name).read_bytes(), payload[path][0])
        for name in ("init", "bind-windows", "terminal"):
            data = (work / "assets/base" / ("ubuntu2404-agent-" + name)).read_bytes()
            compile(data, name, "exec")
            self.assertIn(b"ubuntu2404-agent-v1", data)
        self.assertIn(b"ubuntu2404-agent-apps", (work / "assets/apps/provision.py").read_bytes())
        # 发行版展开只改变安装路径，不改变应用制品、版本或校验依据。
        debian = runpy.run_path(str(PROJECT / "assets/apps/provision.py"))
        ubuntu = runpy.run_path(str(work / "assets/apps/provision.py"))
        for key in ("PASEO", "MAGPIE_VERSION", "OPENCODE_CLIENT", "FILES", "UPSTREAM_SHA256", "NPM_INTEGRITY"):
            self.assertEqual(ubuntu[key], debian[key], key)
        for path, (data, _, _) in payload.items():
            self.assertNotIn("debian13-agent", path)
            self.assertNotIn(b"debian13-agent", data, path)
            if path.endswith(".py"):
                compile(data, path, "exec")

    @unittest.skipUnless(shutil.which("pwsh"), "需要 Linux PowerShell")
    def test_ubuntu_wizard_without_windows(self):
        image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": UBUNTU})
        (self.root / "files").mkdir()
        for name, data in image["delivery_files"]().items():
            (self.root / name).write_bytes(data)
        script = r"""
$ErrorActionPreference = 'Stop'
. ./Prepare-WSL.ps1
function Get-WslRuntime { '服务和内核已安装' }
function Invoke-WslCommand { @{ Code = 0; Text = $list } }
$list = "debian13-agent`nubuntu2404-agent-old"
if ((Get-WslClientTarget 'mock').Code -ne 2) { throw '误选其它实例' }
$list += "`nubuntu2404-agent"
if ((Get-WslClientTarget 'mock').Code -ne 0) { throw '找不到 Ubuntu 实例' }
if (!(Get-WslUpgradePayload).Bytes) { throw '附件未绑定' }
$spec = (Get-WslPackages).Zed
$expected = 'Zed-1.29.3-Portable-x64-ubuntu2404-agent.zip'
if ($spec.portable.fileName -cne $expected) { throw '未绑定 Ubuntu 便携包' }
New-Item -Type File -Path ./files/Zed-1.29.3-Portable-x64.zip | Out-Null
try { Get-WslZedLocation; throw '误用 Debian 便携包' }
catch { if ($_.Exception.Message -notmatch '缺少普通附件') { throw } }
New-Item -Type File -Path "./files/$expected" | Out-Null
$location = Get-WslZedLocation
if ($location.Root -cnotlike '*-ubuntu2404-agent') { throw '错误的便携目录' }
if ((Install-WslZedServer) -ne 'Missing') { throw '应先校验版本，再提示缺少服务端' }
function Get-WslPackages { @{Zed=$spec} }
$spec.portable.fileName = 'Zed-1.29.3-Portable-x64.zip'
try { Get-WslZedLocation; throw '未拒绝 Debian 文件名' }
catch { if ($_.Exception.Message -notmatch '附件定义缺失或无效') { throw } }
try { Install-WslZedServer; throw '未拒绝 Debian 组合' }
catch { if ($_.Exception.Message -notmatch '服务端附件定义无效') { throw } }
Write-Output 'OK Ubuntu'
"""
        result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script], cwd=self.root,
                                capture_output=True, text=True, timeout=20,
                                env={**os.environ, "POWERSHELL_TELEMETRY_OPTOUT": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK Ubuntu", result.stdout)
