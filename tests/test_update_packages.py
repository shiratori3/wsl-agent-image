"""在隔离目录内模拟 GitHub 发布记录和已有交付物。"""

from contextlib import redirect_stdout
import errno
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import runpy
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

    def test_lean_delivery_is_rejected_before_release_lookup(self):
        for profile in ("core", "agent"):
            with self.subTest(profile=profile):
                image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"PROFILE": profile})
                image["write_delivery"](self.out)
                before = self.snapshot()
                with patch.object(tool, "release") as release:
                    for apply in (False, True):
                        with self.assertRaisesRegex(ValueError, f"拒绝 {profile} 精简档"):
                            tool.update(self.out, apply=apply)
                    release.assert_not_called()
                self.assertEqual(before, self.snapshot())

    def test_preview_migration_and_repeat(self):
        before = self.snapshot()
        tool.update(self.out)
        self.assertEqual(before, self.snapshot())
        tool.update(self.out, apply=True)
        raw = (self.out / tool.MANIFEST).read_bytes()
        data = json.loads(raw)
        self.assertEqual(data["winc"], json.loads((PROJECT / tool.MANIFEST).read_bytes())["winc"])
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

    def make_winc(self, extra=False):
        path = self.out / "files/Winc-0.4.409-windows-x64-portable.zip"
        with ZipFile(path, "w") as archive:
            for name in tool.WINC_FILES:
                archive.writestr(name, name.encode())
            if extra:
                archive.writestr("extra.dll", b"bad")
        digest = tool.file_digest(path)
        self.records["DEEIX-AI/Winc", "v0.4.409"] = dict(
            tag_name="v0.4.409", draft=False, prerelease=False,
            assets=[dict(name=path.name, digest="sha256:" + digest)])
        return path, digest

    def full_candidate(self):
        shutil.copytree(PROJECT / "docs", self.src / "docs")
        image = runpy.run_path(str(PROJECT / "image.py"))
        image["write_delivery"](self.out)
        name = json.loads((self.src / tool.MANIFEST).read_bytes())["terminal"]["fileName"]
        terminal = self.out / "files" / name
        terminal.write_bytes(b"terminal")
        tag = "v" + name.split("_")[1]
        self.records["microsoft/terminal", tag] = dict(
            tag_name=tag, draft=False, prerelease=False,
            assets=[dict(name=name, digest="sha256:" + tool.file_digest(terminal))])
        return self.make_winc()

    def test_winc_requires_explicit_and_official_digest(self):
        path, digest = self.full_candidate()
        before = self.snapshot()
        for pin in (None, "0" * 64, "invalid"):
            with self.assertRaises(ValueError):
                tool.update(self.out, apply=True, winc_sha256=pin)
            self.assertEqual(before, self.snapshot())
        tool.update(self.out, winc_sha256=digest)
        self.assertEqual(before, self.snapshot())
        tool.update(self.out, apply=True, winc_sha256=digest)
        expected = {name: hashlib.sha256(name.encode()).hexdigest() for name in tool.WINC_FILES}
        self.assertEqual(json.loads((self.out / tool.MANIFEST).read_bytes())["winc"],
                         dict(fileName=path.name, sha256=digest, files=expected))
        verify = runpy.run_path(str(PROJECT / "lib/windows_assets.py"))["verify"]
        with patch.dict(verify.__globals__, PROJECT=self.src):
            verify(self.out)
        tool.update(self.out)
        path.write_bytes(b"tampered")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.update(self.out, apply=True)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.update(self.out, apply=True, winc_sha256=tool.file_digest(path))
        self.assertEqual(before, self.snapshot())

    def test_second_candidate_cannot_skip_winc_document_upgrade(self):
        _, digest = self.full_candidate()
        first = self.out.with_name("first")
        shutil.copytree(self.out, first)
        tool.update(first, apply=True, winc_sha256=digest)
        before = self.snapshot()
        with patch.object(tool, "release") as release:
            for apply in (False, True):
                for pin in (None, digest):
                    with self.assertRaisesRegex(ValueError, "Winc 起始版本不一致"):
                        tool.update(self.out, apply=apply, winc_sha256=pin)
                    self.assertEqual(before, self.snapshot())
            release.assert_not_called()

    def test_winc_version_change_requires_all_original_documents(self):
        _, digest = self.full_candidate()
        for name in ("请先阅读.md", "files/快速开始.md", "files/发行版说明.md", "files/常见问题与排障.md"):
            path = self.out / name
            original = path.read_bytes()
            path.unlink()
            for missing in (True, False):
                if not missing:
                    path.write_bytes(original + b"personal")
                before = self.snapshot()
                for apply in (False, True):
                    with self.assertRaisesRegex(ValueError, "原说明"):
                        tool.update(self.out, apply=apply, winc_sha256=digest)
                    self.assertEqual(before, self.snapshot())
            path.write_bytes(original)

    def test_winc_document_write_failure_rolls_back_entire_update(self):
        _, digest = self.full_candidate()
        before = self.snapshot()
        replace = Path.replace

        def fail_last_document(path, target):
            if target == self.out / "files/发行版说明.md" and path.name == "new":
                raise PermissionError("busy")
            return replace(path, target)

        with patch.object(Path, "replace", fail_last_document), self.assertRaises(PermissionError):
            tool.update(self.out, apply=True, winc_sha256=digest)
        self.assertEqual(before, self.snapshot())

    def test_winc_rejects_missing_unexpected_or_preview(self):
        with self.assertRaisesRegex(ValueError, "必须提供"):
            tool.update(self.out, apply=True, winc_sha256="0" * 64)
        path, digest = self.make_winc(extra=True)
        with self.assertRaisesRegex(ValueError, "ZIP 结构"):
            tool.update(self.out, apply=True, winc_sha256=digest)
        path, digest = self.make_winc()
        self.records["DEEIX-AI/Winc", "v0.4.409"]["prerelease"] = True
        with self.assertRaisesRegex(ValueError, "正式版"):
            tool.update(self.out, apply=True, winc_sha256=digest)
        path.rename(path.with_name(path.name.replace("x64", "arm64")))
        with self.assertRaisesRegex(ValueError, "命名正确"):
            tool.update(self.out, apply=True, winc_sha256=digest)

    def test_terminal_uses_official_digest(self):
        terminal = self.out / "files/Microsoft.WindowsTerminal_1.25.3131.0_8wekyb3d8bbwe.msixbundle"
        terminal.write_bytes(b"terminal")
        digest = tool.file_digest(terminal)
        self.records["microsoft/terminal", "v1.25.3131.0"] = dict(
            tag_name="v1.25.3131.0", draft=False, prerelease=False,
            assets=[dict(name=terminal.name, digest="sha256:" + digest)])
        data = tool.scan(terminal.parent, None)
        self.assertEqual(data["terminal"], dict(fileName=terminal.name, sha256=digest))
        baseline = tool.assets(terminal.parent)
        terminal.write_bytes(b"not terminal")
        self.assertNotEqual(baseline, tool.assets(terminal.parent))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tool.scan(terminal.parent, None)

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
