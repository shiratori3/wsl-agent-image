"""用合成原件、Git 替身和独立模板目录验证 Core 交接，不运行制品。"""

import hashlib
import io
import json
from pathlib import Path
import runpy
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
CORE = runpy.run_path(str(ROOT / "lib/mkosi_core.py"))
prepare = CORE["prepare"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(name, data, mode="w:gz"):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode=mode) as out:
        entry = tarfile.TarInfo(name)
        entry.size = len(data)
        out.addfile(entry, io.BytesIO(data))
    return stream.getvalue()


class MkosiCoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw, self.inputs = self.root / "raw", self.root / "inputs"
        (self.raw / "apps").mkdir(parents=True)
        (self.raw / "components").mkdir()
        self.enterContext(patch("os.geteuid", return_value=1000))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.bundle = Mock(side_effect=lambda fd, work, target, rev: target.write_bytes(rev.encode()))
        self.enterContext(patch.dict(CORE["ARCHIVE"], _bundle=self.bundle))
        self.pins = {path: sha(rev.encode()) for path, rev in CORE["NATIVE"]["bundles"]().items()}
        for path, rev in CORE["NATIVE"]["bundles"]().items():
            (self.raw / path).write_bytes(rev.encode())
        self.files = {}
        self.enterContext(patch.dict(CORE["NATIVE"], inventory=lambda stage: self.files))

    def add(self, path, data):
        (self.raw / path).write_bytes(data)
        self.files[path] = sha(data)
        return sha(data)

    def fixtures(self):
        builder = CORE["BUILDER"]
        app = builder["app"]
        roles = app.selected_roles("core")
        self.enterContext(patch.dict(app.UPSTREAM_SHA256))
        for role in roles & app.UPSTREAM_SHA256.keys():
            data = archive(f"node-v{app.NODE}-linux-x64/LICENSE", b"node", "w:xz") if role == "node" else role.encode()
            app.UPSTREAM_SHA256[role] = self.add("apps/" + builder["NAMES"][role], data)
        for key in ("NOTICES", "SOURCES"):
            self.enterContext(patch.dict(builder[key]))
        for role in (app.license_roles(roles) - {"node"}) | {"uv-apache"}:
            digest = sha(role.encode())
            self.add(f"apps/license-{role}-{digest}.txt", role.encode())
            builder["NOTICES"][role] = ("unused", digest)
        for name in builder["SOURCES"]:
            builder["SOURCES"][name] = ("unused", self.add("apps/" + name, name.encode()))
        binary = b"\x7fELF\x02\x01" + bytes(10) + b"\x02\0\x3e\0"
        package = {
            "url": "https://invalid.example/chez.tar.gz", "member": "chezmoi", "version": "fixture",
            "download_sha256": self.add("components/chez.tar.gz", archive("chezmoi", binary)),
            "sha256": sha(binary), "licenses": {"chezmoi.LICENSE": {
                "url": "unused", "sha256": self.add("components/chezmoi.LICENSE", b"MIT")}},
        }
        lock = self.root / "components.lock.json"
        lock.write_text(json.dumps({"packages": {"chezmoi": package}}))
        self.enterContext(patch.dict(CORE["ARCHIVE"]["COMPONENTS"], LOCK=lock))
        self.assertEqual(len(self.files), 21)

    def test_restore(self):
        self.fixtures()
        prepare(self.raw, self.inputs, self.pins)
        self.assertEqual(self.bundle.call_count, 2)
        app = CORE["BUILDER"]["app"]
        roles = app.selected_roles("core")
        expected = {name for name, role in app.FILES.items() if role in roles}
        self.assertEqual({p.name for p in self.inputs.iterdir()}, expected | {"SHA256SUMS", "components"})
        snapshot = self.root / "snapshot"
        snapshot.mkdir()
        app.snapshot(self.inputs, snapshot, roles)
        with tarfile.open(snapshot / "licenses") as notes:
            self.assertEqual(notes.extractfile("uv.txt").read(), b"uvuv-apache")
            self.assertEqual(notes.extractfile("node.txt").read(), b"node")
            self.assertEqual(set(notes.getnames()), {role + ".txt" for role in app.license_roles(roles)}
                             | CORE["BUILDER"]["SOURCES"].keys())
        team = runpy.run_path(str(ROOT / "lib/team.py"), init_globals={"PROFILE": "core"})
        team["installation"].__globals__["LOCK"] = self.root / "components.lock.json"
        self.assertIn(team["CHEZ"], team["installation"](self.inputs / "components"))
        with self.assertRaises(FileExistsError):
            prepare(self.raw, self.inputs, self.pins)

    def test_fail_before_git(self):
        self.fixtures()
        key = next(iter(self.pins))
        for pins in ({}, self.pins | {key: "A" * 64}, self.pins | {"extra": "0" * 64},
                     self.pins | {key: "0" * 64}):
            with self.subTest(pins=pins), self.assertRaises(ValueError):
                prepare(self.raw, self.inputs, pins)
        for path in ("apps/SHA256SUMS", "system", "components/chezmoi.LICENSE", key):
            target = self.raw / path
            saved = target.read_bytes() if target.exists() else None
            target.write_bytes(b"changed")
            with self.subTest(path=path), self.assertRaises(ValueError):
                prepare(self.raw, self.inputs, self.pins)
            target.unlink()
            if saved is not None:
                target.write_bytes(saved)
        target = self.raw / key
        target.rename(self.root / "external")
        target.symlink_to(self.root / "external")
        with self.assertRaises(OSError):
            prepare(self.raw, self.inputs, self.pins)
        self.bundle.assert_not_called()
        self.assertFalse(self.inputs.exists())

    def test_failure_cleanup(self):
        self.fixtures()
        self.bundle.side_effect = ValueError("提交不符")
        before = set(self.root.iterdir())
        with self.assertRaisesRegex(ValueError, "提交不符"):
            prepare(self.raw, self.inputs, self.pins)
        self.assertEqual(set(self.root.iterdir()), before)
        with patch("os.geteuid", return_value=0), self.assertRaises(PermissionError):
            prepare(self.raw, self.inputs, self.pins)

    def test_sources(self):
        sources = CORE["SOURCES"]
        self.assertEqual(len(sources), len(set(sources)))
        self.assertFalse({"lib/base.sh", "lib/system.lock", "assets/lean/codex.py"} & set(sources))
        for name in sources:
            source = ROOT / name
            self.assertTrue(source.is_file() and not source.is_symlink() and source.is_relative_to(ROOT))
            target = self.root / ("provision-apps.sh" if name == "lib/provision-apps.sh" else name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        team = runpy.run_path(str(self.root / "lib/team.py"), init_globals={"PROFILE": "core"})
        self.assertIn("usr/local/bin/debian13-agent-terminal", team["payload"]())
        app = runpy.run_path(str(self.root / "assets/apps/provision.py"))
        self.assertEqual(app["selected_roles"]("core"), team["PLAN"]["roles"])
        for name in ("provision-apps.sh", "lib/official_history.py", "assets/base/debian13-agent-bind-windows",
                     "assets/base/debian13-agent-dnsmasq.service", "assets/base/dnsmasq.conf", "assets/base/wsl.conf",
                     "assets/base/resolv.conf", "assets/base/wslg-restart"):
            self.assertTrue((self.root / name).is_file(), name)
