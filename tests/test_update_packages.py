"""在隔离目录内模拟 GitHub 发布记录和已有交付物。"""

from contextlib import redirect_stdout
import errno
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("update_packages", PROJECT / "update_packages.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-packages.")))
        self.src = base / "src"
        self.out = base / "out"
        (self.src / "files").mkdir(parents=True)
        (self.out / "files").mkdir(parents=True)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(tool, "HERE", self.src))
        for name in (tool.SCRIPT, tool.MANIFEST, tool.BAT):
            (self.src / name).write_bytes((PROJECT / name).read_bytes())
        (self.out / tool.ROOTFS).write_bytes(b"root")
        (self.out / tool.SCRIPT).write_bytes(b"old")
        (self.out / tool.SUMS).write_bytes(tool.checksum(b"root", tool.ROOTFS) + tool.checksum(b"old", tool.SCRIPT))
        self.zip = self.out / "files/WSLDashboard.4.5.6.Portable.x64.zip"
        with ZipFile(self.zip, "w") as archive:
            archive.writestr(self.zip.stem + ".exe", b"exe")
        self.msi = self.out / "files/wsl.6.10.0.0.x64.msi"
        self.msi.write_bytes(b"release")
        self.preview = self.out / "files/wsl.6.9.0.0.x64.msi"
        self.preview.write_bytes(b"preview")
        self.records = {}
        for path, tag in [(self.zip, "v4.5.6"), (self.msi, "6.10.0"), (self.preview, "6.9.0")]:
            repo = "owu/wsl-dashboard" if path == self.zip else "microsoft/WSL"
            self.records[repo, tag] = dict(tag_name=tag, draft=False, prerelease=path == self.preview,
                                          assets=[dict(name=path.name, digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())])
        self.enterContext(patch.object(tool, "release", lambda repo, tag: self.records[repo, tag]))

    def snapshot(self):
        return {p: p.read_bytes() for root in (self.src, self.out) for p in root.rglob("*") if p.is_file()}

    def test_apply_keeps_assembled_wizard_in_sync(self):
        modules = "assets/windows/prepare-wsl"
        shutil.copytree(PROJECT / modules, self.src / modules)
        builder = self.src / "scripts/build_prepare_wsl.py"
        builder.parent.mkdir()
        shutil.copyfile(PROJECT / "scripts/build_prepare_wsl.py", builder)
        original = (self.src / tool.SCRIPT).read_bytes()
        tool.update(self.out, apply=True)
        updated = (self.src / tool.SCRIPT).read_bytes()
        self.assertNotEqual(original, updated)
        self.assertEqual(updated, (self.out / tool.SCRIPT).read_bytes())
        subprocess.run([sys.executable, "-IBS", builder, "--check"], check=True, capture_output=True)

    def test_ubuntu_or_mixed_delivery_is_never_updated(self):
        ubuntu = self.out / "files/ubuntu2404-agent.tar.gz"
        ubuntu.write_bytes(b"ubuntu")
        with self.assertRaisesRegex(ValueError, "拒绝 Ubuntu"):
            tool.update(self.out, apply=True)
        ubuntu.unlink()
        (self.out / tool.SCRIPT).write_bytes(b"ubuntu2404-agent")
        with self.assertRaisesRegex(ValueError, "拒绝 Ubuntu"):
            tool.update(self.out, apply=True)
        self.assertEqual((self.out / tool.ROOTFS).read_bytes(), b"root")

    def test_preview_migration_and_repeat(self):
        before = self.snapshot()
        tool.update(self.out)
        self.assertEqual(before, self.snapshot())
        tool.update(self.out, apply=True)
        raw = (self.out / tool.MANIFEST).read_bytes()
        data = json.loads(raw)
        self.assertNotIn("zed", data)
        self.assertEqual(data["wsl"][0]["version"], "6.10.0")
        self.assertTrue(data["wsl"][1]["prerelease"])
        self.assertEqual(data["dashboard"]["exeSha256"], hashlib.sha256(b"exe").hexdigest())
        for name in (tool.SCRIPT, tool.MANIFEST, tool.BAT):
            self.assertEqual((self.out / name).read_bytes(), (self.src / name).read_bytes())
        self.assertEqual((self.out / tool.ROOTFS).read_bytes(), b"root")
        self.assertEqual((self.out / tool.SUMS).read_bytes(), b"".join(
            tool.checksum((self.out / name).read_bytes(), name)
            for name in (tool.ROOTFS, tool.SCRIPT, tool.MANIFEST, tool.PAYLOAD, tool.BAT)))
        self.assertEqual((self.out / tool.PAYLOAD).read_bytes(), tool.UPGRADE["bound"]((self.out / tool.SCRIPT).read_bytes()))
        self.assertIn(hashlib.sha256(raw).hexdigest().encode(), (self.out / tool.SCRIPT).read_bytes())
        tool.update(self.out, "6.9.0", apply=True)
        self.assertEqual(json.loads((self.out / tool.MANIFEST).read_bytes())["wsl"][0]["version"], "6.9.0")
        before = self.snapshot()
        tool.update(self.out, apply=True)
        self.assertEqual(before, self.snapshot())

    def test_migrate_four_entries_with_original_rootfs(self):
        # 已有 BAT 和清单的交付副本只缺升级附件。沿用可信归档，不预先摆放同名文件。
        for name in (tool.MANIFEST, tool.BAT):
            (self.out / name).write_bytes((self.src / name).read_bytes())
            with (self.out / tool.SUMS).open("ab") as stream:
                stream.write(tool.checksum((self.src / name).read_bytes(), name))
        digest = hashlib.sha256(b"root").hexdigest()
        before = self.snapshot()
        tool.update(self.out, rootfs_sha256=digest)
        self.assertEqual(before, self.snapshot())
        tool.update(self.out, apply=True, rootfs_sha256=digest)
        self.assertEqual((self.out / tool.ROOTFS).read_bytes(), b"root")
        self.assertEqual((self.out / tool.PAYLOAD).read_bytes(), tool.UPGRADE["bound"]((self.out / tool.SCRIPT).read_bytes()))
        self.assertEqual(len((self.out / tool.SUMS).read_text().splitlines()), 5)

    def test_unbound_or_modified_upgrade_is_not_overwritten(self):
        target = self.out / tool.PAYLOAD
        for managed in (False, True):
            if managed:
                tool.update(self.out, apply=True)
            target.write_bytes(b"custom")
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, "升级附件"):
                tool.update(self.out, apply=True)
            self.assertEqual(before, self.snapshot())
            target.unlink()
        with self.assertRaisesRegex(ValueError, "升级附件"):
            tool.update(self.out, apply=True)

    def test_migrate_three_entries_and_update_bound_bat(self):
        manifest = (self.src / tool.MANIFEST).read_bytes()
        (self.out / tool.MANIFEST).write_bytes(manifest)
        sums = self.out / tool.SUMS
        sums.write_bytes(sums.read_bytes() + tool.checksum(manifest, tool.MANIFEST))
        before = self.snapshot()
        tool.update(self.out)
        self.assertEqual(before, self.snapshot())
        tool.update(self.out, apply=True)
        bat = self.out / tool.BAT
        self.assertEqual(bat.read_bytes(), (self.src / tool.BAT).read_bytes())
        (self.src / tool.BAT).write_bytes(b"new launcher\r\n")
        tool.update(self.out, apply=True)
        self.assertEqual(bat.read_bytes(), b"new launcher\r\n")
        self.assertTrue(sums.read_bytes().endswith(tool.checksum(bat.read_bytes(), tool.BAT)))
        self.assertEqual((self.out / tool.ROOTFS).read_bytes(), b"root")

    def test_reject_unmanaged_missing_modified_or_linked_bat(self):
        bat = self.out / tool.BAT

        def rejected():
            before = self.snapshot()
            for apply in (False, True):
                with self.assertRaises(ValueError):
                    tool.update(self.out, apply=apply)
                self.assertEqual(before, self.snapshot())

        bat.write_bytes(b"not managed")
        rejected()
        bat.unlink()
        bat.symlink_to("missing")
        rejected()
        bat.unlink()
        tool.update(self.out, apply=True)
        bat.unlink()
        rejected()
        bat.symlink_to(self.src / tool.BAT)
        rejected()
        bat.unlink()
        bat.write_bytes(b"modified")
        rejected()
        bat.write_bytes((self.src / tool.BAT).read_bytes())
        sums = self.out / tool.SUMS
        sums.write_bytes(b"".join(sums.read_bytes().splitlines(keepends=True)[:-1]))
        rejected()

    def test_new_bat_collision_rolls_back(self):
        before = self.snapshot()
        bat = self.out / tool.BAT
        link = tool.os.link

        def race(source, target):
            if target == bat:
                bat.write_bytes(b"unmanaged")
            link(source, target)

        with patch.object(tool.os, "link", race), self.assertRaisesRegex(ValueError, "目标已出现"):
            tool.update(self.out, apply=True)
        self.assertEqual(self.snapshot(), {**before, bat: b"unmanaged"})

    def test_share_without_hardlinks_still_requires_new_destination(self):
        with patch.object(tool.os, "link", side_effect=OSError(errno.ENOTSUP, "no links")):
            tool.update(self.out, apply=True)
            bat = self.out / tool.BAT
            self.assertEqual(bat.read_bytes(), (self.src / tool.BAT).read_bytes())
            bat.write_bytes(b"unmanaged")
            with self.assertRaises(FileExistsError):
                tool.publish_new(self.src / tool.BAT, bat)
            self.assertEqual(bat.read_bytes(), b"unmanaged")

    def test_optional_zed_uses_official_x64_digest(self):
        zed = self.out / "files/zed#1.29.3#4d93508.exe"
        zed.write_bytes(b"test setup")
        digest = hashlib.sha256(zed.read_bytes()).hexdigest()
        self.records["zed-industries/zed", "v1.29.3"] = dict(
            tag_name="v1.29.3", draft=False, prerelease=False,
            assets=[dict(name="Zed-x86_64.exe", digest="sha256:" + digest)])
        tool.update(self.out, apply=True)
        self.assertEqual(json.loads((self.out / tool.MANIFEST).read_bytes())["zed"],
                         {"fileName": zed.name, "sha256": digest})
        baseline = tool.assets(zed.parent)
        zed.write_bytes(b"tampered")
        self.assertNotEqual(baseline, tool.assets(zed.parent))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.update(self.out, apply=True)
        self.assertEqual(before, self.snapshot())

    def test_terminal_and_portable_use_different_trust_sources(self):
        terminal = self.out / "files/Microsoft.WindowsTerminal_1.25.3131.0_8wekyb3d8bbwe.msixbundle"
        terminal.write_bytes(b"terminal")
        digest = tool.file_digest(terminal)
        self.records["microsoft/terminal", "v1.25.3131.0"] = dict(
            tag_name="v1.25.3131.0", draft=False, prerelease=False,
            assets=[dict(name=terminal.name, digest="sha256:" + digest)])
        portable = self.out / "files/Zed-1.29.3-Portable-x64.zip"
        portable.write_bytes(b"local zip")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "便携包"):
            tool.update(self.out, apply=True)
        self.assertEqual(before, self.snapshot())
        trusted = dict(fileName=portable.name, sha256=tool.file_digest(portable), files={"Zed.exe": "a" * 64})
        data = tool.scan(terminal.parent, None, trusted)
        self.assertEqual(data["zed"]["portable"], trusted)
        self.assertEqual(data["terminal"], dict(fileName=terminal.name, sha256=digest))
        baseline = tool.assets(terminal.parent)
        terminal.write_bytes(b"not terminal")
        self.assertNotEqual(baseline, tool.assets(terminal.parent))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.scan(terminal.parent, None, trusted)

    def test_zed_server_requires_matching_build_and_both_digests(self):
        directory = self.out / "files"
        archive = directory / "Zed-1.29.3-Portable-x64.zip"
        archive.write_bytes(b"portable")
        portable = dict(fileName=archive.name, sha256=tool.file_digest(archive))
        server = directory / tool.ZED_SERVER
        server.write_bytes(gzip.compress(b"server"))
        spec = dict(fileName=server.name, sha256=tool.file_digest(server),
                    version="1.29.3+stable.395." + "d" * 40,
                    binarySha256=hashlib.sha256(b"server").hexdigest())
        self.records["zed-industries/zed", "v1.29.3"] = dict(
            tag_name="v1.29.3", draft=False, prerelease=False,
            assets=[dict(name=server.name, digest="sha256:" + spec["sha256"])])
        self.assertEqual(tool.scan(directory, None, portable, spec)["zed"]["server"], spec)
        for invalid in (None, dict(spec, version="1.29.3"), dict(spec, version="1.29.4+stable.395." + "d" * 40),
                        dict(spec, binarySha256="0" * 64)):
            with self.assertRaises(ValueError):
                tool.scan(directory, None, portable, invalid)
        before = tool.assets(directory)
        server.write_bytes(b"bad")
        self.assertNotEqual(before, tool.assets(directory))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.scan(directory, None, portable, spec)

    def test_reject_mismatch(self):
        for path in (self.msi, self.zip, self.out / tool.ROOTFS, self.out / tool.SCRIPT):
            original = path.read_bytes()
            path.write_bytes(b"changed")
            before = self.snapshot()
            with self.assertRaises(ValueError):
                tool.update(self.out, apply=True)
            self.assertEqual(before, self.snapshot())
            path.write_bytes(original)

    def test_unexpected_archive_layout(self):
        with ZipFile(self.zip, "a") as archive:
            archive.writestr("other.exe", b"x")
        asset = self.records["owu/wsl-dashboard", "v4.5.6"]["assets"][0]
        asset["digest"] = "sha256:" + hashlib.sha256(self.zip.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "ZIP 结构"):
            tool.update(self.out, apply=True)

    def test_rollback(self):
        replace = Path.replace

        def fail_last(path, target):
            if target == self.out / tool.SUMS and path.name == "new":
                raise PermissionError("busy")
            return replace(path, target)

        for existing in (False, True):
            if existing:
                tool.update(self.out, apply=True)
                (self.src / tool.BAT).write_bytes(b"updated\r\n")
            before = self.snapshot()
            with patch.object(Path, "replace", fail_last), self.assertRaises(PermissionError):
                tool.update(self.out, apply=True)
            self.assertEqual(before, self.snapshot())
            self.assertFalse(list(self.out.rglob(".packages-*")))

    def test_failed_restore_keeps_backup_and_continues(self):
        before = self.snapshot()
        replace = Path.replace

        def fail_restore(path, target):
            if target == self.out / tool.SUMS or (target == self.out / tool.SCRIPT and path.name == "old"):
                raise PermissionError("busy")
            return replace(path, target)

        with patch.object(Path, "replace", fail_restore), self.assertRaisesRegex(RuntimeError, "未完全恢复"):
            tool.update(self.out, apply=True)
        self.assertEqual(next(self.out.glob(".packages-*/old")).read_bytes(), b"old")
        self.assertFalse((self.out / tool.MANIFEST).exists())
        for path in (self.src / tool.SCRIPT, self.src / tool.MANIFEST):
            self.assertEqual(path.read_bytes(), before[path])

    def test_trusted_hash_and_changed_asset(self):
        with self.assertRaisesRegex(ValueError, "可信摘要"):
            tool.update(self.out, apply=True, rootfs_sha256="0" * 64)
        scan = tool.scan

        def changed(*args):
            result = scan(*args)
            self.msi.write_bytes(b"changed")
            return result

        with patch.object(tool, "scan", changed), self.assertRaisesRegex(ValueError, "安装包发生变化"):
            tool.update(self.out, apply=True)
        self.assertEqual((self.out / tool.SCRIPT).read_bytes(), b"old")
