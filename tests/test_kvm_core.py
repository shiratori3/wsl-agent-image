"""只用合成字节测试同任务 KVM 交接；禁止联网、启动客体或执行原件。"""

import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
K = runpy.run_path(str(ROOT / "lib/kvm_core.py"))
B = K["BUILD"]
N = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
sha = B["sha"]


@unittest.skipUnless(hasattr(os, "memfd_create") and os.getuid() and os.getgid(), "需普通用户和 memfd")
class CoreTrialTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch("tarfile.open", side_effect=AssertionError))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "cache"
        self.bundles = self.root / "bundles"
        self.job = self.root / "job"
        self.archive = self.root / "A"
        self.archive.write_bytes(b"not a tar file")
        self.archive.chmod(0o400)
        self.digest = sha(self.archive.read_bytes())
        self.cache.mkdir(mode=0o700)
        self.bundles.mkdir(mode=0o700)
        self.pins = {}
        for name in N["bundles"]():
            (self.bundles / Path(name).name).write_bytes(name.encode())
            (self.bundles / Path(name).name).chmod(0o400)
            self.pins[name] = sha(name.encode())
        self.inventory = {name: sha(name.encode()) for name in N["inventory"]("core")}
        self.inspect = Mock()
        load = runpy.run_path

        def fixture(path, *args, **kwargs):
            module = load(path, *args, **kwargs)
            if Path(path).name == "native_inputs.py":
                module["inventory"] = lambda stage: self.inventory
            elif Path(path).name == "mkosi_git.py":
                module["inspect_private"] = self.inspect
            elif Path(path).name == "mkosi_core.py":
                module["prepare"].__globals__["_assemble"] = self.assemble
            return module

        self.enterContext(patch("runpy.run_path", side_effect=fixture))

    def assemble(self, work, stage):
        app = runpy.run_path(str(ROOT / "lib/app_inputs.py"))["app"]
        names = {name for name, role in app.FILES.items() if role in app.selected_roles("core")}
        for name in names | {"SHA256SUMS", "components/chezmoi", "components/licenses/chezmoi.LICENSE"}:
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())

    def download(self):
        urls = {}

        def fetch(url, path, limit):
            self.assertTrue(url.startswith("https://"))
            self.assertTrue(0 < limit <= 256 << 20)
            name = path.relative_to(self.cache).as_posix()
            urls[name] = url
            path.write_bytes(name.encode())

        K["locked_inputs"](self.cache, fetch)
        self.assertEqual(urls.keys(), self.inventory.keys())
        self.assertEqual(len(set(urls.values())), 21)
        self.assertTrue(any(url.startswith("https://nodejs.org/dist/") for url in urls.values()))
        self.assertEqual(sum("raw.githubusercontent.com" in url for url in urls.values()), 10)
        self.assertIn("https://codeload.github.com/lightpanda-io/browser/tar.gz/"
                      "6e6e18813f52794f00bf1809cd60f4798e3e4992", urls.values())

    def prepare(self):
        return K["prepare"](self.job, self.archive, self.digest, self.cache, self.bundles, self.pins)

    def test_trial_only(self):
        self.download()
        digest = self.prepare()
        self.inspect.assert_called_once()
        meta = B["record"](self.job / B["JOB"], digest)
        self.assertEqual(meta["format"], "wsl-agent-kvm-core-trial-v1")
        self.assertEqual(meta["stage"], "trial-a-to-b")
        self.assertIs(meta["approved"], False)
        self.assertIs(meta["publish"], False)
        self.assertNotIn("baseline_result", meta)
        self.assertEqual(meta["bundle_sha256"], self.pins)
        self.assertEqual((self.job / "base.tar.gz").read_bytes(), self.archive.read_bytes())
        self.assertEqual((self.job / "mkosi.conf").read_bytes(), B["config"]("core"))
        self.assertEqual((self.job / "payload/phase").read_bytes(), b"restore\n")
        with self.assertRaisesRegex(ValueError, "配方不匹配"):
            B["check"](self.job, digest)
        with self.assertRaisesRegex(ValueError, "配方不匹配"):
            B["accept"](self.job, digest, self.archive, self.digest, self.digest, self.root / "result")
        self.assertFalse((self.root / "result").exists())
        with self.assertRaises(ValueError):
            self.prepare()

    def test_download_boundary(self):
        fetch = Mock(side_effect=lambda url, path, limit: path.write_bytes(b"wrong"))
        self.cache.chmod(0o755)
        with self.assertRaises(ValueError):
            K["locked_inputs"](self.cache, fetch)
        fetch.assert_not_called()
        self.cache.chmod(0o700)
        for _ in range(2):
            with self.assertRaises(ValueError):
                K["locked_inputs"](self.cache, fetch)
        fetch.assert_called_once()

    def test_noble_trial_templates(self):
        self.download()
        distro = "ubuntu-24.04"
        digest = K["prepare"](self.job, self.archive, self.digest, self.cache, self.bundles, self.pins, distro)
        meta = B["record"](self.job / B["JOB"], digest)
        self.assertEqual(meta["recipe"]["distro"], distro)
        self.assertEqual((self.job / "mkosi.conf").read_bytes(), B["config"]("core", distro))
        self.assertEqual((self.job / "payload/phase").read_bytes(), b"restore\n")
        build = self.job / "payload/build"
        self.assertFalse((build / "system.lock").exists())
        self.assertTrue((build / "system.ubuntu-24.04.lock").is_file())
        self.assertTrue((build / "lib/kvm_noble_audit.py").is_file())
        self.assertFalse((self.job / "payload/inputs/tools").exists())
        self.assertFalse(list(build.rglob("debian13-agent-*")))
        self.assertIn(b"ubuntu2404-agent-v1", (build / "assets/base/ubuntu2404-agent-bind-windows").read_bytes())
        self.assertIn(b"ubuntu2404-agent-apps", (build / "assets/apps/provision.py").read_bytes())
        opts = {"PROFILE": "core", "DISTRO": distro}
        def payload(root):
            return runpy.run_path(str(root / "lib/team.py"), init_globals=opts)["payload"]()
        self.assertEqual(payload(build), payload(ROOT))
        with self.assertRaisesRegex(ValueError, "配方不匹配"):
            B["check"](self.job, digest)

    def test_reject_before_processing(self):
        self.download()
        self.archive.chmod(0o600)
        with self.assertRaises(ValueError):
            self.prepare()
        self.archive.chmod(0o400)
        with patch.object(self, "digest", "0" * 64), self.assertRaises(ValueError):
            self.prepare()
        for directory in (self.cache, self.cache / "apps", self.bundles):
            extra = directory / "extra"
            extra.mkdir()
            with self.assertRaises(ValueError):
                self.prepare()
            extra.rmdir()
        with patch.dict(self.pins, {next(iter(self.pins)): "0" * 64}), self.assertRaises(ValueError):
            self.prepare()
        (self.cache / next(iter(self.inventory))).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.prepare()
        self.inspect.assert_not_called()
        self.assertFalse(self.job.exists())

    def test_recheck(self):
        self.download()
        with patch.dict(B, config=lambda stage, distro: b"WithNetwork=yes\n"), self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.job.exists())
        with patch.object(self, "assemble", side_effect=lambda work, stage: (stage / "extra").mkdir()):
            with self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(self.job.exists())


if __name__ == "__main__":
    unittest.main()
