"""用合成字节验证 Noble 试验工作包，不访问真实缓存或执行归档。"""

import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
B = runpy.run_path(str(ROOT / "lib/mkosi_build.py"))
DISTRO = "ubuntu-24.04"


class NobleTests(unittest.TestCase):
    def test_config(self):
        for stage in ("baseline", "core"):
            recipe, _ = B["trial_recipe"](stage, DISTRO)
            self.assertIn("lib/kvm-live-guest.sh", recipe["sources"])
            self.assertIn("lib/kvm_noble_audit.py", recipe["sources"])
            self.assertNotIn("lib/system.lock", recipe["sources"])
            debian = B["config"](stage)
            self.assertEqual(B["config"](stage, DISTRO),
                             debian.replace(b"Distribution=debian", b"Distribution=ubuntu")
                             .replace(b"Release=trixie", b"Release=noble")
                             .replace(b"BaseTrees=base.tar.gz", b"BaseTrees=/var/tmp/wsl-mkosi/base"))
        with self.assertRaises(ValueError):
            B["config"]("core", "ubuntu")

    def test_archive_dispatch(self):
        baseline, image, audit = Mock(), Mock(), Mock()
        modules = {"baseline.py": {"check_archive": baseline}, "image.py": {"verify_image": image},
                   "kvm_noble_audit.py": {"check_metadata": audit}}
        archive = ROOT / "lib/base.sh"
        digest = B["file_sha"](archive)
        with patch("runpy.run_path", side_effect=lambda path, **kw: modules[Path(path).name]) as loader:
            B["verify_archive"]("baseline", archive, digest, DISTRO)
            B["verify_archive"]("core", archive, digest, DISTRO)
            loader.assert_any_call(str(ROOT / "image.py"), init_globals={"DISTRO": DISTRO, "PROFILE": "core"})
            self.assertEqual(baseline.call_args.args[1:], (digest, DISTRO))
            image.assert_called_once_with(archive, locked=True)
            self.assertEqual(audit.call_args_list, [call(archive, "baseline"), call(archive, "core")])
            audit.side_effect = ValueError("能力变化")
            with self.assertRaisesRegex(ValueError, "能力变化"):
                B["verify_archive"]("core", archive, digest, DISTRO)


@unittest.skipUnless(hasattr(os, "memfd_create") and os.getuid() and os.getgid(), "需普通用户和 memfd")
class NobleJobTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job, self.cache = self.root / "job", self.root / "cache"
        self.cache.mkdir(mode=0o700)
        load = runpy.run_path
        target = load(str(ROOT / "lib/targets.py"))
        self.base = target["NOBLE_BASE"]
        self.names = B["noble_names"]()
        self.assertEqual(len(self.names), 217)
        self.inventory = {name: B["sha"](name.encode()) for name in [self.base, *self.names]}
        for name in self.inventory:
            path = self.cache / name
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.write_bytes(name.encode())
            path.chmod(0o600)
        self.verify, self.tools, self.inspect, self.audit = Mock(), Mock(), Mock(), Mock()

        def fixture(path, **kw):
            name = Path(path).name
            if name == "kvm_noble.py":
                return {"inventory": lambda: self.inventory, "verify": self.verify}
            if name == "targets.py":
                return target | {"NOBLE_SHA256": self.inventory[self.base]}
            if name == "noble_tools.py":
                return load(path) | {"verified": self.tools}
            if name == "base_audit.py":
                return {"inspect_base": self.inspect}
            if name == "kvm_noble_audit.py":
                return {"check_metadata": self.audit}
            return load(path, **kw)

        self.enterContext(patch("runpy.run_path", side_effect=fixture))

    def test_trial_only(self):
        digest = B["prepare_noble"](self.job, self.cache)
        self.verify.assert_called_once_with(self.cache)
        self.tools.assert_called_once()
        self.assertEqual(self.inspect.call_args.args[1:], (self.inventory[self.base], DISTRO))
        self.assertEqual(self.audit.call_args.args[1], "wsl")
        self.assertEqual(B["check_noble"](self.job, digest), "baseline")
        with self.assertRaisesRegex(ValueError, "配方不匹配"):
            B["check"](self.job, digest)
        payload = self.job / "payload"
        self.assertEqual((payload / "phase").read_bytes(), b"baseline\n")
        self.assertFalse((payload / "build/system.lock").exists())
        for name in ("system.ubuntu-24.04.lock", "assets/base/ubuntu.sources", "lib/noble_tools.py",
                     "lib/kvm_noble_audit.py"):
            self.assertTrue((payload / "build" / name).is_file())
        for src, dest in self.names.items():
            self.assertEqual((payload / "inputs" / dest).read_bytes(), src.encode())
        (payload / "build/system.lock").write_bytes(b"extra")
        with self.assertRaises(ValueError):
            B["check_noble"](self.job, digest)

    def test_refuse(self):
        self.verify.side_effect = ValueError("证据不符")
        with self.assertRaisesRegex(ValueError, "证据不符"):
            B["prepare_noble"](self.job, self.cache)
        self.verify.side_effect = None
        self.audit.side_effect = ValueError("能力不符")
        with self.assertRaisesRegex(ValueError, "能力不符"):
            B["prepare_noble"](self.job, self.cache)
        (self.cache / "system/docker.asc").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "原生输入审计拒绝"):
            B["prepare_noble"](self.job, self.cache)
        self.assertFalse(self.job.exists())
