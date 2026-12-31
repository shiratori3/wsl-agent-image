"""只用合成字节和隔离清单验证离线制作入口。"""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("make_zed_portable", PROJECT / "scripts/make_zed_portable.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PortableTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-zed.")))
        self.root = root
        self.src = root / "project"
        self.extracted = root / "extracted"
        self.licenses = root / "licenses"
        self.output = root / "result"
        self.installer = root / "installer.bin"
        self.installer.write_bytes(b"not an installer")
        self.enterContext(patch.object(tool, "PROJECT", self.src))
        self.enterContext(patch.dict(tool.WINDOWS["manifest"].__globals__, PROJECT=self.src))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.packages = json.loads((PROJECT / "files/packages.json").read_bytes())
        zed = self.packages["zed"]
        zed["sha256"] = sha(self.installer.read_bytes())
        self.portable = zed["portable"]
        self.portable["sha256"] = "0" * 64
        self.members = {
            "Zed.exe": b"synthetic client",
            "bin/zed.exe": b"synthetic cli",
            "README.md": b"readme",
            "Start-Zed.cmd": b"first\r\nsecond\r\n",
            "licenses/Apache-2.0.txt": b"apache",
            "licenses/GPL-3.txt": b"gpl",
            "licenses/Zed-Terms.rtf": b"terms",
        }
        self.portable["files"] = {name: sha(content) for name, content in self.members.items()}
        self.members[tool.SETTINGS] = b'{"auto_update":false}\n'
        assets = self.src / "assets/zed"
        self.client = self.extracted / "{app}/Zed.exe"
        self.cli = self.extracted / "{code_GetInstallDir}/bin/zed.exe"
        inputs = {
            self.client: self.members["Zed.exe"],
            self.cli: self.members["bin/zed.exe"],
            self.extracted / "embedded/englishLicense.rtf": b"terms",
            self.licenses / "Apache-2.0": b"apache",
            self.licenses / "GPL-3": b"gpl",
            assets / "README.md": b"readme",
            assets / "Start-Zed.cmd": b"first\nsecond\r\n",
            assets / "settings.json": self.members[tool.SETTINGS],
        }
        for path, content in inputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (self.src / "files").mkdir()
        self.bind()

    def bind(self):
        raw = json.dumps(self.packages).encode()
        (self.src / "files/packages.json").write_bytes(raw)
        (self.src / "Prepare-WSL.ps1").write_text(f"$expectedPackagesHash = '{sha(raw)}'\n")

    def invoke(self, *, confirm=True, distro=None, source=None):
        argv = ["scripts/make_zed_portable.py", "--installer", str(self.installer),
                "--licenses", str(self.licenses), "--output", str(self.output)]
        argv.extend(["--extracted", str(self.extracted)] if source is None else source)
        if confirm:
            argv.append("--confirm-license")
        if distro is not None:
            argv.extend(["--distro", distro])
        with patch("sys.argv", argv):
            tool.main()

    def reject(self, pattern, **options):
        with self.assertRaisesRegex(SystemExit, pattern):
            self.invoke(**options)
        self.assertFalse(os.path.lexists(self.output))
        self.assertEqual(list(self.root.glob(".zed-*")), [])

    def use_source_templates(self):
        locked = json.loads((PROJECT / "files/packages.json").read_bytes())["zed"]["portable"]["files"]
        for name in ("README.md", tool.LAUNCHER):
            (self.src / "assets/zed" / name).write_bytes((PROJECT / "assets/zed" / name).read_bytes())
            self.portable["files"][name] = locked[name]
        self.bind()

    def test_ubuntu_review_is_separate(self):
        self.use_source_templates()
        bindings = [self.src / "files/packages.json", self.src / "Prepare-WSL.ps1"]
        original = [path.read_bytes() for path in bindings]
        self.invoke(distro="ubuntu-24.04")
        archive = self.output / "Zed-1.29.3-Portable-x64-ubuntu2404-agent.zip"
        review = archive.with_name(archive.name + ".review.sha256")
        self.assertEqual(set(self.output.iterdir()), {archive, review})
        self.assertEqual(review.read_bytes(), f"{sha(archive.read_bytes())}  {archive.name}\n".encode())
        self.assertEqual(original, [path.read_bytes() for path in bindings])
        self.assertNotIn("--portable-sha256", self.log.getvalue())
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(z.namelist(), sorted(self.members))
            launcher = z.read(tool.LAUNCHER)
            self.assertIn(b"--wsl ubuntu2404-agent /home/agent\r\n", launcher)
            self.assertNotIn(b"\n", launcher.replace(b"\r\n", b""))
            self.assertIn(b"`ubuntu2404-agent`", z.read("README.md"))
            self.assertNotIn(b"Prepare-WSL.ps1", z.read("README.md"))
            self.assertNotIn(b"debian13-agent", launcher + z.read("README.md"))
            for name in self.members.keys() - {tool.LAUNCHER, "README.md"}:
                self.assertEqual(z.read(name), self.members[name])
        with self.assertRaisesRegex(ValueError, "内部 SHA-256"):
            tool.WINDOWS["verify_portable"](archive, self.portable)
        self.output = self.root / "default"
        self.invoke()
        with zipfile.ZipFile(self.output / self.portable["fileName"]) as z:
            self.assertIn(b"--wsl debian13-agent /home/agent\r\n", z.read(tool.LAUNCHER))
            self.assertEqual(sha(z.read("README.md")), self.portable["files"]["README.md"])

    def test_historical_readme_still_rejects_other_changes(self):
        self.use_source_templates()
        path = self.src / "assets/zed/README.md"
        path.write_bytes(path.read_bytes() + b"\n")
        self.reject("成员 SHA-256 不匹配：README.md")

    def test_ubuntu_requires_both_source_and_rendered_locks(self):
        self.reject("Ubuntu 文本 SHA-256", distro="ubuntu-24.04")
        self.use_source_templates()
        with patch.dict(tool.TARGETS, render=lambda data, distro: data):
            self.reject("Ubuntu 文本 SHA-256", distro="ubuntu-24.04")
        (self.src / "assets/zed/Start-Zed.cmd").write_bytes(b"modified")
        self.reject("成员 SHA-256 不匹配：Start-Zed.cmd", distro="ubuntu-24.04")
        self.use_source_templates()
        self.client.write_bytes(b"modified")
        self.reject("成员 SHA-256 不匹配：Zed.exe", distro="ubuntu-24.04")

    def test_repeatable_review_only(self):
        manifest = self.src / "files/packages.json"
        original = manifest.read_bytes()
        self.invoke()
        path = self.output / self.portable["fileName"]
        self.assertEqual(list(self.output.iterdir()), [path])
        self.assertEqual(manifest.read_bytes(), original)
        self.assertIn("不得直接替换", self.log.getvalue())
        self.assertIn("--portable-sha256", self.log.getvalue())
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.namelist(), sorted(self.members))
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.create_system, 3)
                self.assertEqual(info.external_attr, 25165824)
                self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(archive.read(info), self.members[info.filename])
        self.portable["sha256"] = sha(path.read_bytes())
        self.assertIn(self.portable["sha256"], self.log.getvalue())
        self.bind()
        self.output = self.root / "second"
        self.invoke()
        self.assertIn("与当前清单一致", self.log.getvalue())
        self.assertEqual(path.read_bytes(), (self.output / path.name).read_bytes())

    def test_confirmation_and_binding(self):
        with self.assertRaises(SystemExit):
            self.invoke(confirm=False)
        self.assertFalse(self.output.exists())
        self.installer.write_bytes(b"wrong")
        self.reject("安装包 SHA-256")
        (self.src / "files/packages.json").write_bytes(b"{}")
        self.reject("未绑定")

    def test_inno_requires_explicit_selection_and_license(self):
        with patch.dict(tool.EXTRACT, extract=Mock(side_effect=AssertionError)):
            auto = ["--extract-inno", "--pe-work-root", str(self.root)]
            manual = ["--extracted", str(self.extracted)]
            for args in ([], auto + manual, ["--extract-inno"], manual + ["--tool-cache", str(self.root)],
                         manual + ["--pe-work-root", str(self.root)]):
                self.reject("2", source=args)
            self.reject("2", source=auto, confirm=False)
            self.installer.write_bytes(b"changed")
            self.reject("安装包 SHA-256", source=auto)

    def test_inno_offline_matches_manual_and_cleans_before_publish(self):
        self.use_source_templates()
        self.invoke(distro=tool.UBUNTU)
        original = {p.name: p.read_bytes() for p in self.output.iterdir()}
        self.output = self.root / "auto"
        cache = self.root / "cache"
        cache.mkdir()
        argv = ["--extract-inno", "--pe-work-root", str(self.root), "--tool-cache", str(cache)]
        worker = runpy.run_path(str(PROJECT / "lib/zed_extract_worker.py"))
        run = subprocess.run
        env = {key: os.getenv(key) for key in ("TEMP", "TMP")}

        def simulate(cmd, **kwargs):
            if cmd[0] != "bwrap":
                self.assertEqual(list(self.root.glob("zed-inno-*")), [])
                return run(cmd, **kwargs)
            self.assertIn("--unshare-all", cmd)
            self.assertIn("--clearenv", cmd)
            self.assertEqual(json.loads(kwargs["input"]), self.packages["zed"])
            self.assertEqual(cmd[cmd.index("/input") - 1], str(self.installer))
            self.assertEqual(cmd[cmd.index("/input") - 2], "--ro-bind")
            work = Path(cmd[cmd.index("--bind") + 1])
            self.assertEqual(str(work), os.environ["TEMP"])
            self.assertEqual(str(work), os.environ["TMP"])
            with patch.dict(worker["write"].__globals__, OUT=work), redirect_stdout(io.StringIO()) as log:
                for path in self.extracted.rglob("*"):
                    if path.is_file():
                        raw = path.read_bytes()
                        worker["write"](str(path.relative_to(self.extracted)), raw, sha(raw))
            return subprocess.CompletedProcess(cmd, 0, log.getvalue().encode())

        prepare = Mock()
        with patch.dict(tool.EXTRACT["extract"].__wrapped__.__globals__, prepare=prepare), \
                patch("subprocess.run", side_effect=simulate):
            self.invoke(distro=tool.UBUNTU, source=argv)
        self.assertEqual(prepare.call_args.args[1], cache)
        self.assertEqual(env, {key: os.getenv(key) for key in env})
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.output.iterdir()})
        self.assertFalse(list(self.root.glob(".zed-*")))

    def test_locked_cache_never_falls_back(self):
        cache = self.root / "cache"
        cache.mkdir()
        args = ["--extract-inno", "--pe-work-root", str(self.root), "--tool-cache", str(cache)]
        name = tool.EXTRACT["TOOLS"][0]["name"]
        with patch("urllib.request.build_opener", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError):
            self.reject("binary_refinery", source=args)
            (cache / name).write_bytes(b"altered")
            self.reject("工具长度或 SHA-256", source=args)
            self.assertEqual((cache / name).read_bytes(), b"altered")

    def test_inno_tool_unpack_and_locked_download(self):
        cache = self.root / "cache"
        cache.mkdir()
        items = [dict(item) for item in tool.EXTRACT["TOOLS"]]
        with tarfile.open(cache / items[0]["name"], "w:gz") as archive:
            for rel in ("refinery/lib/inno/archive.py", "setup.py"):
                archive.addfile(tarfile.TarInfo("example/" + rel))
        for index, item in enumerate(items[1:]):
            with zipfile.ZipFile(cache / item["name"], "w") as wheel:
                wheel.writestr(f"module{index}/__init__.py", b"")
        for item in items:
            raw = (cache / item["name"]).read_bytes()
            item.update(bytes=len(raw), sha256=sha(raw))
        prepare = tool.EXTRACT["prepare"]
        with patch.dict(prepare.__globals__, TOOLS=items), patch("urllib.request.build_opener") as opener:
            prepare(self.root / "offline", cache)
            opener.assert_not_called()
            opener.return_value.open.side_effect = [(cache / i["name"]).open("rb") for i in items]
            prepare(self.root / "online", None)
            self.assertEqual([c.args[0] for c in opener.return_value.open.call_args_list],
                             [i["source"] for i in items])
        for folder in ("online", "offline"):
            actual = {str(p.relative_to(self.root / folder)) for p in (self.root / folder).rglob("*") if p.is_file()}
            self.assertEqual(actual, {"refinery/lib/inno/archive.py", "module0/__init__.py", "module1/__init__.py"})

    def test_inno_static_mapping_and_embedded_checks(self):
        worker = runpy.run_path(str(PROJECT / "lib/zed_extract_worker.py"))
        files = []
        expected = dict.fromkeys(("README.md", "Start-Zed.cmd", "licenses/Apache-2.0.txt", "licenses/GPL-3.txt"))
        english = SimpleNamespace(Name="english", LicenseText="{\\rtf synthetic}")
        expected[tool.TERMS] = sha(english.LicenseText.encode())
        for index in range(10):
            name = f"dir/file{index}"
            tree = "{app}" if index else "{code:GetInstallDir}"
            dest = tree + "/" + name
            expected[name] = sha(name.encode())
            files.append(SimpleNamespace(dupe=False, encrypted=False, checksum_type=SimpleNamespace(name="SHA256"),
                                         checksum=bytes.fromhex(expected[name]), size=len(name), data=name.encode(),
                                         path="data/" + dest, setup=SimpleNamespace(Destination=dest.replace("/", "\\"))))
        archive = SimpleNamespace(version=(6, 4, 3), files=files, setup_info=SimpleNamespace(Languages=[english]),
                                  extractor=lambda f: lambda: f.data, check_file=lambda f, data: data)
        unpack = worker["unpack"]
        with patch.dict(unpack.__globals__, OUT=self.root), redirect_stderr(io.StringIO()):
            unpack(archive, expected.copy())
            self.assertEqual((self.root / "{code_GetInstallDir}/dir/file0").read_bytes(), b"dir/file0")
            self.assertEqual((self.root / "{app}/dir/file1").read_bytes(), b"dir/file1")
            files[-1].checksum = bytes(32)
            with self.assertRaisesRegex(ValueError, "Inno 成员或摘要"):
                unpack(archive, expected.copy())
            archive.setup_info.Languages.append(SimpleNamespace(Name="other", LicenseText="different"))
            with self.assertRaisesRegex(ValueError, "多语言"):
                unpack(archive, expected.copy())

    def test_inno_cleanup_refuses_replacement(self):
        def replace(cmd, **kwargs):
            work = Path(cmd[cmd.index("--bind") + 1])
            path = work / "sample"
            path.write_bytes(b"original")
            records = json.dumps(["sample", path.stat().st_ino, 8, sha(b"original")]).encode()
            path.rename(work / "old")
            path.write_bytes(b"original")
            return subprocess.CompletedProcess(cmd, 0, records)

        with patch.dict(tool.EXTRACT["extract"].__wrapped__.__globals__, prepare=Mock()), \
                patch("subprocess.run", side_effect=replace):
            self.reject("清理未完成.*身份", source=["--extract-inno", "--pe-work-root", str(self.root)])
        work, = self.root.glob("zed-inno-*")
        self.assertEqual((work / "sample").read_bytes(), b"original")

    def test_extra_duplicate_missing_and_modified(self):
        for name in ("{app}/data/secret", "{app}/plugin.dll", "{app}/bin/zed.exe",
                     "{app}/..\\outside", "embedded/extra", "unknown"):
            with self.subTest(name=name):
                path = self.extracted / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"extra")
                self.reject("未绑定|重复|非法|只应含")
                path.unlink()
                if path.parent.name == "data":
                    path.parent.rmdir()
        self.client.write_bytes(b"changed")
        self.reject("成员 SHA-256")
        self.client.unlink()
        self.reject("缺少")

    def test_links_and_output_boundaries(self):
        self.output = self.extracted / "out"
        self.reject("独立")
        self.output = self.root / "existing"
        self.output.mkdir()
        with self.assertRaisesRegex(SystemExit, "不覆盖"):
            self.invoke()
        self.assertEqual(list(self.output.iterdir()), [])
        self.output = self.root / "new"
        target = self.root / "outside"
        self.client.rename(target)
        self.client.symlink_to(target)
        self.reject("普通文件")
        self.client.unlink()
        os.link(target, self.client)
        self.reject("普通文件")
        self.cli.parent.rename(self.root / "bin")
        self.cli.parent.symlink_to(self.root / "bin")
        self.reject("未绑定")

    def test_license_and_parent_link(self):
        (self.licenses / "GPL-3").write_bytes(b"wrong")
        self.reject("成员 SHA-256 不匹配：licenses/GPL-3.txt")
        link = self.root / "link"
        link.symlink_to(self.root)
        self.output = link / "out"
        self.reject("普通目录")

    def test_failure_cleanup(self):
        with patch.dict(tool.WINDOWS, verify_portable=Mock(side_effect=ValueError("复核失败"))):
            self.reject("复核失败")
        with patch.dict(tool.WINDOWS, publish=Mock(side_effect=subprocess.CalledProcessError(1, "mv"))):
            self.reject("mv")

    def test_publish_race(self):
        publish = tool.WINDOWS["publish"]

        def occupy(stage, output):
            self.assertEqual(list(stage.iterdir()), [stage / self.portable["fileName"]])
            output.mkdir()
            (output / "existing").write_bytes(b"keep")
            publish(stage, output)

        with patch.dict(tool.WINDOWS, publish=occupy):
            with self.assertRaisesRegex(SystemExit, "未覆盖"):
                self.invoke()
        self.assertEqual(list(self.output.iterdir()), [self.output / "existing"])
        self.assertEqual((self.output / "existing").read_bytes(), b"keep")
        self.assertEqual(list(self.root.glob(".zed-*")), [])


if __name__ == "__main__":
    unittest.main()
