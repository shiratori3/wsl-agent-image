"""未登记的 Debian 瘦种子只能由独立归档摘要授权，不能代替正式登记。"""

import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_public_seed import NAME, PUBLIC, ROOT, SHA, synthetic_core


PIN = "--public-seed-sha256"
PROJECTION = PUBLIC["PROJECTION"]


class LocalSeedTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="local-seed.")))
        self.seed = self.work / NAME
        self.cache = self.work / "cache"
        self.cache.mkdir(mode=0o700)
        self.out = self.work / "delivery"

    def command(self, *trust, distro="debian-13", profile="core", seed=None):
        return [str(ROOT / "image.py"), "archive", "--distro", distro, "--profile", profile,
                "--seed", str(seed or self.seed), "--cache", str(self.cache), "--output", str(self.out), *trust]

    def reject(self, *trust, error, **kwargs):
        result = subprocess.run([sys.executable, "-IBS", *self.command(*trust, **kwargs)],
                                capture_output=True, text=True, timeout=30,
                                env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.work), "LC_ALL": "C"})
        self.assertIn(result.returncode, (1, 2), result.stdout)
        self.assertIn(error, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.work.glob(".archive-*")))

    def test_size_checked_before_snapshot(self):
        snapshot = PUBLIC["OCI"]["BACKEND"]["snapshot"]
        dest = self.work / "copy.tar.gz"
        for size in (PUBLIC["OCI"]["LIMITS"][2] + 1, 0):
            with self.seed.open("wb") as stream:
                stream.truncate(size)
            with patch.object(Path, "open", side_effect=AssertionError("不应创建快照")), \
                    self.assertRaisesRegex(ValueError, "本地瘦种子大小"):
                snapshot(self.seed, "0" * 64, dest, local_public=True)
            self.assertFalse(dest.exists())
        self.reject(PIN, "0" * 64, error="本地瘦种子大小")

    def test_trust_and_scope(self):
        digest = SHA(b"fixture")
        self.seed.write_bytes(b"fixture")
        self.reject(error="required")
        for other in ("--seed-sha256", "--public-release-sha256"):
            self.reject(PIN, digest, other, digest, error="not allowed with argument")
        self.reject(PIN, digest, distro="ubuntu-24.04", error="Debian 13")
        self.reject(PIN, digest, seed=self.work / "debian13-agent.tar.gz", error="原名")
        self.reject("--seed-sha256", digest, error="原名")
        self.reject("--public-release-sha256", digest, error="未登记")
        self.reject(PIN, digest, profile="full", error="runtime")
        self.reject(PIN, digest, "--runtime", str(self.work), error="不接受运行层")
        self.reject(PIN, "latest", error="SHA-256")
        self.reject(PIN, "0" * 64, profile="agent", error="独立可信摘要不符")
        alias = self.work / "alias"
        self.seed.rename(alias)
        self.seed.symlink_to(alias)
        self.reject(PIN, digest, error="链接")
        self.seed.unlink()
        self.seed.hardlink_to(alias)
        self.reject(PIN, digest, error="独立普通文件")

    def test_locked_projection_and_offline_cli(self):
        if not sys.flags.isolated:
            subprocess.run([sys.executable, "-IBS", "-c",
                            "import sys, unittest; sys.path.insert(0, 'tests'); unittest.main(module=None)",
                            self.id()], cwd=ROOT, check=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.work)})
            return
        core = self.work / "core.tar.gz"
        core.write_bytes(synthetic_core(self.work))
        self.reject(PIN, SHA(core.read_bytes()), seed=core, error="原名")
        self.seed.write_bytes(core.read_bytes())
        self.reject(PIN, SHA(self.seed.read_bytes()), error="夹带延后项")
        self.seed.unlink()
        image = PROJECTION["image_module"]()
        entries = {name: (data, 0o644, 0, None) for name, data in PROJECTION["notices"]().items()}
        entries[image["MARKER"]] = PROJECTION["MARKER"].encode(), 0o644, 0, None
        rewrite = PROJECTION["TREE"]["rewrite"]
        rewrite(core, self.seed, entries, PROJECTION["roots"](image) | entries.keys())
        digest = SHA(self.seed.read_bytes())
        self.seed.chmod(0o400)
        for name, data, error in ((next(iter(entries)), b"bad", "Docker 通知"),
                                  (image["MARKER"], image["MARKER_TEXT"].encode(), "构建标记"),
                                  ("etc/shadow", b"root:!:0::::::\n", "账号文件权限"),
                                  ("etc/machine-id", b"initialized", "machine-id"),
                                  ("var/lib/dpkg/status", b"", "系统锁")):
            bad = self.work / name.replace("/", "-") / NAME
            bad.parent.mkdir()
            rewrite(self.seed, bad, {name: (data, 0o644, 0, None)}, {name})
            self.reject(PIN, SHA(bad.read_bytes()), seed=bad, error=error)

        # 只替代外部缓存和夹具无法提供的二进制摘要；实际执行 CLI、快照、锁验、覆盖与发布。
        load = runpy.run_path

        def prepare(cache, inputs, distro, profile, *, runtime):
            self.assertEqual((cache, distro, profile, runtime), (self.cache, "debian-13", "core", None))
            names = {*image["TEAM_FILES"], *image["CHEZ_FILES"], *image["OPTIONAL_FILES"],
                     *(n for n in image["LEAN_FILES"] if n.startswith(image["AGENT"])), image["NODE_HOME"] + "bin/node"}
            result = {}
            for name in names:
                path = self.work / "rootfs" / name
                link = os.readlink(path) if path.is_symlink() else None
                result[name] = (None if link else path, stat.S_IMODE(path.lstat().st_mode),
                                1000 if name.startswith(image["AGENT"]) else 0, link)
            return result

        def fixture(path, *args, **kwargs):
            self.assertNotIn(Path(path).name, ("public_seed.py", "public_seed_registry.py"))
            module = load(path, *args, **kwargs)
            if Path(path) == ROOT / "image.py":
                files = module["CHEZ_FILES"]
                files.update({name: (SHA(b"fixture\n"), mode) for name, (_, mode) in files.items()})
                files = module["LIGHTPANDA_FILES"]
                files.update(dict.fromkeys(files, SHA(b"fixture\n")))
            elif Path(path) == ROOT / "lib/archive_apps.py":
                module["prepare"] = prepare
            return module

        with patch.object(runpy, "run_path", fixture), patch("socket.socket", side_effect=AssertionError), \
                patch.object(sys, "argv", self.command(PIN, digest)):
            self.assertEqual(load(str(ROOT / "image.py"))["main"](), 0)
        self.assertTrue((self.out / image["SPEC"]["archive"]).is_file())
        self.assertEqual(SHA(self.seed.read_bytes()), digest)
        self.assertFalse(list(self.cache.iterdir()))
        self.assertFalse(list(self.work.glob(".archive-*")))
