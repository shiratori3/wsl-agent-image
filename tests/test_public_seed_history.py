"""在临时源码副本中验证旧种子兼容范围，不依赖 Git、缓存或远端。"""

from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PIN = "8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf"
REVIEW = "docs/maintainers/audit/debian-core-b86471a.json"


class HistoricalSeedTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="seed-history.")))
        for name in ("lib", "assets/base", "assets/apps", "assets/lean", "assets/docker-notices"):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("build.sh", "components.lock.json", "prepare_components.py", "image.py", REVIEW):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.root / name)

    def load(self):
        return runpy.run_path(str(self.root / "lib/public_seed.py"))

    def test_only_original_registration_uses_historical_sources(self):
        for name in ("lib/app_inputs.py", "lib/team.py", "image.py", "assets/apps/provision.py",
                     "assets/apps/magpie-plugins.lock.json"):
            with (self.root / name).open("ab") as stream:
                stream.write(b"\n")
        public = self.load()
        record, raw = public["approved"](PIN)
        self.assertEqual("sha256:" + public["OCI"]["sha"](raw), record["digest"])
        with self.assertRaisesRegex(ValueError, "本地配方"):
            public["manifest"](record["revision"], record["result"], record["size"], record["seed_sha256"])
        changed = dict(record, review_sha256="1" * 64)
        approved = public["approved"]
        with patch.dict(approved.__globals__, APPROVED_RELEASES=(changed,)):
            with self.assertRaisesRegex(ValueError, "未登记"):
                approved(PIN)
            with self.assertRaisesRegex(ValueError, "本地配方"):
                approved(public["PLAN"]["digest"](changed))

    def test_swapped_bundle_roles_are_rejected(self):
        bundles = runpy.run_path(str(self.root / "lib/native_inputs.py"))["bundles"]
        original = bundles()
        with (self.root / "assets/apps/provision.py").open("a") as stream:
            stream.write('\nCOMMITS["zinit"], COMMITS["p10k"] = COMMITS["p10k"], COMMITS["zinit"]\n')
        self.assertEqual(bundles(), original)
        with self.assertRaisesRegex(ValueError, "提交角色"):
            self.load()["approved"](PIN)

    def test_live_inputs_remain_bound(self):
        for name, extra in (
            (REVIEW, b"\n"), ("lib/system.lock", b"\n"), ("assets/lean/help.txt", b"\n"),
            ("lib/public_projection.py", b"\n"), ("lib/native_plan.py", b"\n"),
            ("assets/docker-notices/docker-ce/NOTICE", b"\n"),
            ("lib/public_seed_b86471a.py", b'\nSHARED["image.py"] = "0" * 64\n'),
            ("lib/app_inputs.py", b'\nNAMES["mise"] = "other.tar.gz"\n'),
            ("assets/apps/provision.py", b'\nCOMMITS["zinit"] = "a" * 40\n'),
        ):
            with self.subTest(name=name):
                path = self.root / name
                data = path.read_bytes()
                try:
                    path.write_bytes(data + extra)
                    with self.assertRaises(ValueError):
                        self.load()["approved"](PIN)
                finally:
                    path.write_bytes(data)
