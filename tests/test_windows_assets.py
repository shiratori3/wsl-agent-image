"""只用内存制品和隔离缓存验证 Windows 附件准备及完整交付。"""

from contextlib import redirect_stdout
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_BZIP2, ZIP_LZMA, ZIP_STORED, ZipFile, ZipInfo


PROJECT = Path(__file__).resolve().parents[1]
MANIFEST = "files/packages.json"
SCRIPT = "Prepare-WSL.ps1"
SUMS = "files/SHA256SUMS.txt"
ORDERED = ("files/debian13-agent.tar.gz", SCRIPT, MANIFEST, "files/upgrade-commands.py", "Prepare-WSL.bat")
DOCS = ("请先阅读.md", "files/快速开始.md", "files/常见问题与排障.md", "files/发行版说明.md")
SETTINGS = "data/config/settings.json"


def load(name):
    spec = importlib.util.spec_from_file_location(name, PROJECT / "lib" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


assets = load("windows_assets")
UPGRADE = load("upgrade_payload").build()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zipped(members, compression=ZIP_STORED):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=compression) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class DeliveryLayoutTests(unittest.TestCase):
    def test_lean_delivery_and_document_links(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        for distro in ("debian-13", "ubuntu-24.04"):
            for profile in ("core", "agent"):
                selection = dict(distro=distro, profile=profile)
                with self.subTest(**selection), tempfile.TemporaryDirectory(dir=tmp) as folder:
                    image = runpy.run_path(str(PROJECT / "image.py"),
                                           init_globals={"DISTRO": distro, "PROFILE": profile})
                    root = Path(folder) / "delivery"
                    (root / "files").mkdir(parents=True)
                    (root / image["SPEC"]["archive"]).write_bytes(b"rootfs")
                    image["write_delivery"](root)
                    assets.verify(root, complete=False, **selection)
                    self.assertEqual(len(snapshot(root)), 10)
                    script = (root / SCRIPT).read_text(encoding="utf-8-sig")
                    self.assertIn(image["MARKER_TEXT"].strip() + r"\n", script)
                    self.assertIn("5 个精简系统组件", script)
                    self.assertNotIn("13 个专属系统组件", script)
                    docs = {root / name: (root / name).read_text() for name in DOCS}
                    for path, text in docs.items():
                        self.assertIn(f"`{profile}`", text)
                        self.assertIn(image["SPEC"]["archive"].replace("/", "\\"), text)
                        self.assertNotRegex(text, r"\{\{|\}\}")
                        for link in re.findall(r"\]\(([^)]+)\)", text):
                            name, _, anchor = link.partition("#")
                            target = (path.parent / name).resolve()
                            self.assertIn(target, docs)
                            if anchor:
                                headings = re.findall(r"^#{1,6} +(.+)$", docs[target], re.M)
                                self.assertIn(anchor, {h.lower().replace(" ", "-") for h in headings})
                    self.assertEqual("just -g setup codex" in docs[root / DOCS[1]], profile == "agent")
                    source = Path(folder) / "windows"
                    source.mkdir()
                    for name in assets.manifest(distro)[1]:
                        (source / name).write_bytes(b"attachment")
                    with patch.object(assets, "check"):
                        assets.attach(source, root, **selection)
                        self.assertEqual(len(snapshot(root)), 17)
                        with self.assertRaises(ValueError):
                            assets.verify(root, distro=distro)

    def test_exact_files_for_both_products(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        for distro, archive in (("debian-13", ORDERED[0]), ("ubuntu-24.04", "files/ubuntu2404-agent.tar.gz")):
            with self.subTest(distro=distro), tempfile.TemporaryDirectory(dir=tmp, prefix="agent-layout.") as folder:
                delivery = Path(folder) / "delivery"
                (delivery / "files").mkdir(parents=True)
                (delivery / archive).write_bytes(b"rootfs")
                image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": distro})
                image["write_delivery"](delivery)
                other = "ubuntu-24.04" if distro == "debian-13" else "debian-13"
                foreign = assets.DOCS["render"](PROJECT, other, assets.manifest(other)[0])
                expected = {archive, *ORDERED[1:], *DOCS, SUMS}
                for complete, count in ((False, 10), (True, 17)):
                    if complete:
                        source = Path(folder) / "assets"
                        source.mkdir()
                        for name in assets.manifest(distro)[1]:
                            (source / name).write_bytes(b"attachment")
                            expected.add("files/" + name)
                        with patch.object(assets, "check"):
                            assets.attach(source, delivery, distro=distro)
                    self.assertEqual(len(expected), count)
                    self.assertEqual(set(snapshot(delivery)), expected)
                    # 只模拟附件内容校验，保留真实清单、文档、向导绑定和文件集合检查。
                    with patch.object(assets, "check"):
                        assets.verify(delivery, complete=complete, distro=distro)
                        for name in DOCS:
                            path = delivery / name
                            content = path.read_bytes()
                            path.unlink()
                            with self.assertRaisesRegex(ValueError, "交付目录文件集合不匹配"):
                                assets.verify(delivery, complete=complete, distro=distro)
                            path.write_bytes(content + b"{{slug}}")
                            with self.assertRaisesRegex(ValueError, "交付文件与源码不符"):
                                assets.verify(delivery, complete=complete, distro=distro)
                            path.write_bytes(foreign[name])
                            with self.assertRaisesRegex(ValueError, "交付文件与源码不符"):
                                assets.verify(delivery, complete=complete, distro=distro)
                            path.write_bytes(content)
                        extra = delivery / "quick-start.md"
                        extra.write_bytes((delivery / "请先阅读.md").read_bytes())
                        with self.assertRaisesRegex(ValueError, r"交付目录文件集合不匹配：quick-start\.md"):
                            assets.verify(delivery, complete=complete, distro=distro)
                        extra.unlink()


class UbuntuAssetsTests(unittest.TestCase):
    def test_portable_is_the_only_target_specific_attachment(self):
        deb, old = assets.manifest()
        ubuntu, new = assets.manifest("ubuntu-24.04")
        before = deb["zed"].pop("portable")
        after = ubuntu["zed"].pop("portable")
        self.assertEqual(deb, ubuntu)
        self.assertEqual(old.pop(before["fileName"]), (before["sha256"], None))
        self.assertEqual(new.pop(after["fileName"]), (after["sha256"], None))
        self.assertEqual(old, new)
        self.assertEqual(len(new), 6)
        self.assertNotEqual(before["sha256"], after["sha256"])
        self.assertEqual(before["files"].keys(), after["files"].keys())
        self.assertEqual({n for n, h in before["files"].items() if after["files"][n] != h},
                         {"Start-Zed.cmd", "README.md"})
        for distro, wrong in (("debian-13", after), ("ubuntu-24.04", before)):
            with self.assertRaisesRegex(ValueError, "版本不匹配"):
                assets.PACKAGES["zed_version"](wrong, deb["zed"]["server"], distro=distro)

    def test_ubuntu_does_not_resign_new_shared_inputs(self):
        zed = assets.manifest()[0]["zed"]
        zed["portable"]["files"]["licenses/Zed-Terms.rtf"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "共享输入"):
            assets.ubuntu_portable(zed)


class WindowsAssetsTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-assets.")))
        self.project = base / "project"
        self.cache = base / "cache"
        self.output = base / "output"
        self.delivery = base / "delivery"
        self.cache.mkdir()
        (self.project / "files").mkdir(parents=True)
        (self.project / "assets/zed").mkdir(parents=True)
        (self.project / "assets/zed/settings.json").write_bytes(b"{}\n")
        shutil.copytree(PROJECT / "docs", self.project / "docs")
        (self.project / "Prepare-WSL.bat").write_bytes(b"bat")
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(assets, "PROJECT", self.project))
        self.download = self.enterContext(patch.object(assets, "download", side_effect=self.fetch))
        self.packages = json.loads((PROJECT / MANIFEST).read_bytes())
        self.urls = {}
        self.blobs = {}
        for item in self.packages["wsl"]:
            version = item["version"]
            name = f"wsl.{version}.0.x64.msi"
            item["sha256"] = self.official("microsoft/WSL", version, name, name.encode())
        dashboard = self.packages["dashboard"]
        version = dashboard["version"]
        self.dashboard = f"WSLDashboard.{version}.Portable.x64.zip"
        self.exe = Path(self.dashboard).stem + ".exe"
        dashboard["exeSha256"] = sha(b"dashboard")
        dashboard["zipSha256"] = self.official("owu/wsl-dashboard", "v" + version, self.dashboard,
                                                zipped({self.exe: b"dashboard"}))
        terminal = self.packages["terminal"]
        name = terminal["fileName"]
        terminal["sha256"] = self.official("microsoft/terminal", "v" + name.split("_")[1], name, b"terminal")
        zed = self.packages["zed"]
        tag = "v" + zed["fileName"].split("#")[1]
        zed["sha256"] = self.official("zed-industries/zed", tag, zed["fileName"], b"zed", "Zed-x86_64.exe")
        server = zed["server"]
        server["binarySha256"] = sha(b"server")
        server["sha256"] = self.official("zed-industries/zed", tag, server["fileName"], gzip.compress(b"server"))
        self.portable = zed["portable"]
        self.members = {name: name.encode() for name in self.portable["files"]}
        self.portable["files"] = {name: sha(data) for name, data in self.members.items()}
        self.members[SETTINGS] = b"{}\n"
        self.seed_portable()
        self.bind()

    def official(self, repo, tag, name, data, remote=None):
        self.urls[f"https://github.com/{repo}/releases/download/{tag}/{remote or name}"] = name
        self.blobs[name] = data
        return sha(data)

    def fetch(self, url, path):
        path.write_bytes(self.blobs[self.urls[url]])

    def seed_portable(self):
        name = self.portable["fileName"]
        data = zipped(self.members)
        self.blobs[name] = data
        self.portable["sha256"] = sha(data)
        (self.cache / name).write_bytes(data)

    def bind(self):
        raw = (json.dumps(self.packages, indent=2) + "\n").encode()
        (self.project / MANIFEST).write_bytes(raw)
        (self.project / SCRIPT).write_text(
            f"    $expectedPackagesHash = '{sha(raw)}'\n    $expectedUpgradeHash = '{sha(UPGRADE)}'\n")

    def base_delivery(self):
        (self.delivery / "files").mkdir(parents=True)
        base = {name: (self.project / name).read_bytes() for name in (SCRIPT, MANIFEST, "Prepare-WSL.bat")}
        base.update(assets.DOCS["render"](self.project, "debian-13", self.packages))
        base[ORDERED[0]] = b"rootfs"
        base[ORDERED[3]] = UPGRADE
        base[SUMS] = "".join(f"{sha(base[name])}  {name}\n" for name in ORDERED).encode()
        for name, data in base.items():
            (self.delivery / name).write_bytes(data)
        return base

    def test_download_cache_and_no_overwrite(self):
        assets.prepare(self.cache, self.output)
        self.assertCountEqual([call.args[0] for call in self.download.call_args_list], self.urls)
        self.assertEqual(snapshot(self.cache), self.blobs)
        self.assertEqual(snapshot(self.output), self.blobs)
        self.download.reset_mock()
        for offline in (False, True):
            target = self.output.with_name(f"hit-{offline}")
            assets.prepare(self.cache, target, offline=offline)
            self.assertEqual(snapshot(target), self.blobs)
        (self.output / "keep").write_bytes(b"original")
        with self.assertRaises((ValueError, FileExistsError)):
            assets.prepare(self.cache, self.output)
        self.assertEqual(snapshot(self.output), {**self.blobs, "keep": b"original"})
        self.download.assert_not_called()

    def test_offline_missing(self):
        with self.assertRaises(ValueError):
            assets.prepare(self.cache, self.output, offline=True)
        self.download.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_empty_cache_only_gets_official_assets_and_requires_user_zip(self):
        name = self.portable["fileName"]
        (self.cache / name).unlink()
        for offline in (True, False):
            with self.assertRaisesRegex(ValueError, r"scripts/make_zed_portable\.py"):
                assets.prepare(self.cache, self.output, offline=offline)
            self.assertFalse(self.output.exists())
            if offline:
                self.download.assert_not_called()
        self.assertCountEqual([call.args[0] for call in self.download.call_args_list], self.urls)
        self.assertEqual(snapshot(self.cache), {k: v for k, v in self.blobs.items() if k != name})
        (self.cache / name).write_bytes(self.blobs[name])
        self.download.reset_mock()
        assets.prepare(self.cache, self.output, offline=True)
        self.download.assert_not_called()
        self.assertEqual(snapshot(self.output), self.blobs)

    def test_repacked_zip_requires_explicit_pin_and_unchanged_members(self):
        # 换包工具仍需联网核对六件，此处只替换发布记录查询。
        tool = assets.PACKAGES["update"]
        namespace = tool.__globals__
        self.enterContext(patch.dict(namespace, HERE=self.project, verify_upstream=lambda *a: False))
        before = self.base_delivery()
        for name, data in self.blobs.items():
            (self.delivery / "files" / name).write_bytes(data)
        archive = self.delivery / "files" / self.portable["fileName"]
        candidate = zipped(dict(reversed(self.members.items())))
        archive.write_bytes(candidate)
        digest = assets.sha(archive)
        self.assertNotEqual(digest, self.portable["sha256"])
        for pin in (None, "0" * 64, "abc"):
            with self.assertRaises(ValueError):
                tool(self.delivery, apply=True, portable_sha256=pin)
        tool(self.delivery, portable_sha256=digest)
        self.assertEqual((self.project / MANIFEST).read_bytes(), before[MANIFEST])
        for field in ("Zed.exe", SETTINGS, "other"):
            archive.write_bytes(zipped({**self.members, field: b"changed"}))
            with self.assertRaises(ValueError):
                tool(self.delivery, apply=True, portable_sha256=assets.sha(archive))
        archive.write_bytes(candidate)
        terminal = self.delivery / "files" / self.packages["terminal"]["fileName"]
        terminal.unlink()
        with self.assertRaisesRegex(ValueError, "只允许变更"):
            tool(self.delivery, apply=True, portable_sha256=digest)
        self.assertEqual((self.project / MANIFEST).read_bytes(), before[MANIFEST])
        terminal.write_bytes(self.blobs[terminal.name])
        tool(self.delivery, apply=True, portable_sha256=digest)
        self.assertEqual(assets.manifest()[0]["zed"]["portable"]["sha256"], digest)
        assets.verify(self.delivery)

    def test_offline_corrupt_cache(self):
        for name, data in self.blobs.items():
            (self.cache / name).write_bytes(data)
        (self.cache / self.dashboard).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            assets.prepare(self.cache, self.output, offline=True)
        self.download.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_unbound_manifest(self):
        with (self.project / MANIFEST).open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaises(ValueError):
            assets.prepare(self.cache, self.output)
        self.download.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_full_mode_has_exactly_two_wsl_packages(self):
        first, second = self.packages["wsl"]
        self.packages["wsl"] = [first]
        self.assert_rejected()
        self.packages["wsl"].append(second)
        self.packages["wsl"].append(dict(self.packages["wsl"][1], version="8.0.0"))
        self.assert_rejected()
        self.download.assert_not_called()

    def test_windows_unpacker_requires_compatible_compression(self):
        encrypted = ZipInfo("Zed.exe")
        encrypted.flag_bits = 1
        with self.assertRaisesRegex(ValueError, "Windows 向导不支持"):
            assets.PACKAGES["check_windows_entry"](encrypted)
        for compression in (ZIP_BZIP2, ZIP_LZMA):
            for name, members in ((self.portable["fileName"], self.members),
                                  (self.dashboard, {self.exe: b"dashboard"})):
                with self.subTest(compression=compression, name=name):
                    path = self.cache / name
                    path.write_bytes(zipped(members, compression))
                    with self.assertRaisesRegex(ValueError, "Windows 向导不支持"):
                        assets.check(path, assets.sha(path), self.packages)

    def test_download_digest_mismatch(self):
        self.download.side_effect = lambda url, path: path.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            assets.prepare(self.cache, self.output)
        self.download.assert_called()
        self.assertFalse(self.output.exists())
        self.assertEqual(snapshot(self.cache), {self.portable["fileName"]: self.blobs[self.portable["fileName"]]})

    def test_interrupt_then_resume(self):
        def interrupt(url, path):
            if self.download.call_count == 2:
                path.write_bytes(b"partial")
                raise KeyboardInterrupt
            self.fetch(url, path)

        self.download.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            assets.prepare(self.cache, self.output)
        self.assertFalse(self.output.exists())
        first = self.download.call_args_list[0].args[0]
        names = (self.portable["fileName"], self.urls[first])
        self.assertEqual(snapshot(self.cache), {name: self.blobs[name] for name in names})
        self.download.reset_mock()
        self.download.side_effect = self.fetch
        assets.prepare(self.cache, self.output)
        self.assertCountEqual([call.args[0] for call in self.download.call_args_list], self.urls.keys() - {first})
        self.assertEqual(snapshot(self.output), self.blobs)

    def assert_rejected(self):
        self.bind()
        with self.assertRaises(ValueError):
            assets.prepare(self.cache, self.output)
        self.assertFalse(self.output.exists())

    def test_dashboard_members_and_digest(self):
        for members in ({"other.exe": b"dashboard"}, {self.exe: b"dashboard", "extra": b""}, {self.exe: b"wrong"}):
            with self.subTest(members=members):
                data = zipped(members)
                self.blobs[self.dashboard] = data
                self.packages["dashboard"]["zipSha256"] = sha(data)
                (self.cache / self.dashboard).write_bytes(data)
                self.assert_rejected()

    def test_portable_members_and_settings(self):
        original = self.members.copy()
        for name, data in (("extra.dll", b"extra"), ("Zed.exe", None), ("Zed.exe", b"wrong"),
                           (SETTINGS, None), (SETTINGS, b'{"other":true}')):
            with self.subTest(name=name, data=data):
                self.members = original.copy()
                if data is None:
                    del self.members[name]
                else:
                    self.members[name] = data
                self.seed_portable()
                self.assert_rejected()

    def test_server_binary_digest(self):
        self.packages["zed"]["server"]["binarySha256"] = sha(b"wrong")
        self.assert_rejected()

    def test_server_version(self):
        server = self.packages["zed"]["server"]
        server["version"] = "9.9.9+" + server["version"].split("+")[1]
        self.assert_rejected()

    def test_complete_delivery(self):
        assets.prepare(self.cache, self.output)
        expected = self.base_delivery()
        assets.attach(self.output, self.delivery)
        expected.update({f"files/{name}": data for name, data in self.blobs.items()})
        self.assertEqual(len(expected), 17)
        self.assertEqual(snapshot(self.delivery), expected)
        assets.verify(self.delivery)
        for name in (*expected, "files/unexpected"):
            with self.subTest(name=name):
                path = self.delivery / name
                path.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    assets.verify(self.delivery)
                if name in expected:
                    path.write_bytes(expected[name])
                else:
                    path.unlink()
        (self.delivery / "files" / self.dashboard).unlink()
        with self.assertRaises(ValueError):
            assets.verify(self.delivery)

    def test_invalid_source_not_attached(self):
        assets.prepare(self.cache, self.output)
        before = self.base_delivery()
        (self.output / self.dashboard).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            assets.attach(self.output, self.delivery)
        self.assertEqual(snapshot(self.delivery), before)

    def test_rewritten_delivery_checksums_do_not_replace_source_binding(self):
        assets.prepare(self.cache, self.output)
        base = self.base_delivery()
        assets.attach(self.output, self.delivery)
        payload = ORDERED[3]
        base[payload] = b"changed"
        base[SCRIPT] = base[SCRIPT].replace(sha(UPGRADE).encode(), sha(base[payload]).encode())
        for name in (payload, SCRIPT):
            (self.delivery / name).write_bytes(base[name])
        (self.delivery / SUMS).write_text("".join(f"{sha(base[name])}  {name}\n" for name in ORDERED))
        with self.assertRaises(ValueError):
            assets.verify(self.delivery)


if __name__ == "__main__":
    unittest.main()
