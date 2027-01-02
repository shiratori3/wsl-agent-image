"""Ubuntu 单层清单、空登记及离线发布边界；不访问注册表。"""

import argparse
import gzip
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from test_public_seed_history import synthetic_review


ROOT = Path(__file__).resolve().parents[1]
TARGETS = runpy.run_path(str(ROOT / "lib/public_targets.py"))
PUBLIC = TARGETS["public_seed"]("ubuntu-24.04")
DEBIAN = TARGETS["public_seed"]("debian-13")
PACKAGE = "shiratori3/wsl-agent-image-ubuntu2404-core-public"
SHA = PUBLIC["OCI"]["sha"]
PIN = PUBLIC["PLAN"]["digest"]
REV = "1" * 40
CORE = "2" * 64
SEED = "3" * 64


# 对命令行入口设置硬失败哨兵，避免通用错误处理掩盖触碰凭据、网络或 Debian 实现。
GUARD = """
import getpass, os, runpy, socket, ssl, sys
from pathlib import Path
def fail(*args, **kwargs):
    os._exit(90)
getpass.getpass = socket.socket = fail
sys.stdin = type("NoInput", (), {"buffer": property(fail), "read": fail})()
original = runpy.run_path
def guarded(path, *args, **kwargs):
    name = Path(path).name
    if name in {"public_seed.py", "public_seed_registry.py", "public_seed_push.py"}:
        fail()
    module = original(path, *args, **kwargs)
    if name == "noble_public_projection.py" and substitute:
        def verify(seed, digest):
            if seed == Path(sys.argv[sys.argv.index("--seed")+1]) or seed.stat().st_mode & 0o777 != 0o600:
                fail()
            print("已核验私有快照")
        module["verify"] = verify
    return module
runpy.run_path = guarded
sys.argv.pop(0)
substitute = sys.argv.pop(0) == "fixture"
original(sys.argv[0], run_name="__main__")
"""


class NoblePublicSeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = PUBLIC["PROJECTION"]["docker_result"](CORE)
        cls.raw = PUBLIC["manifest"](REV, cls.result, 123, SEED)
        cls.record = dict(format="wsl-agent-public-seed-release-v2", source=PUBLIC["SOURCE"], package=PACKAGE,
                          revision=REV, result=cls.result, size=123, seed_sha256=SEED,
                          digest="sha256:" + SHA(cls.raw), review_sha256="4" * 64)

    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="test-noble-oci.")))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("禁止联网")))

    def cli(self, script, *args, fixture=False):
        return subprocess.run([sys.executable, "-IBS", "-c", GUARD, "fixture" if fixture else "real",
                               ROOT / "scripts" / script, "--distro", "ubuntu-24.04", *args],
                              stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20,
                              env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.work)})

    def test_exact_target_scope_and_layer(self):
        self.assertEqual(TARGETS["DISTROS"], ("debian-13", "ubuntu-24.04"))
        parser = argparse.ArgumentParser()
        TARGETS["add_distro"](parser)
        self.assertEqual(parser.parse_args([]).distro, "debian-13")
        self.assertEqual(parser.parse_args(["--distro", "debian-13"]).distro, "debian-13")
        with self.assertRaises(ValueError):
            TARGETS["public_seed"]("../public_seed.py")
        self.assertEqual(PUBLIC["PULL_SCOPE"], f"repository:{PACKAGE}:pull")
        self.assertEqual(PUBLIC["PUSH_SCOPE"], f"repository:{PACKAGE}:pull,push")
        doc = json.loads(self.raw)
        self.assertEqual(doc["annotations"]["io.wsl-agent.target"], "ubuntu-24.04/amd64/public-seed")
        self.assertEqual(doc["annotations"]["io.wsl-agent.slug"], "ubuntu2404-agent")
        self.assertEqual(doc["annotations"]["io.wsl-agent.package"], PACKAGE)
        self.assertEqual(doc["config"]["digest"], "sha256:" + SHA(b"{}"))
        self.assertEqual(doc["layers"], [{
            "mediaType": "application/vnd.wsl-agent.public-seed.v2.tar+gzip",
            "digest": "sha256:" + SEED, "size": 123,
            "annotations": {"org.opencontainers.image.title": "ubuntu2404-public-seed.tar.gz"},
        }])
        self.assertNotIn(b"debian", self.raw)

    def test_no_debian_approval_or_network_fallback(self):
        self.assertEqual(PUBLIC["APPROVED_RELEASES"], ())
        out = self.work / "out"
        for pin in (DEBIAN["HISTORICAL_RELEASE"], PIN(self.record)):
            with self.assertRaisesRegex(ValueError, "未登记"):
                PUBLIC["approved"](pin)
            with self.assertRaisesRegex(ValueError, "未登记"):
                PUBLIC["fetch"](pin, out)
            result = self.cli("pull_public_core.py", "--release-sha256", pin, "--output", out)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("尚无公开签核登记", result.stderr)
            self.assertFalse(out.exists())

    def test_rebuild_manifest_before_approval(self):
        approved = PUBLIC["approved"]
        self.record = dict(self.record)
        review = synthetic_review(self.work, self.record, self.raw, SHA)
        with patch.dict(approved.__globals__, APPROVED_RELEASES=(self.record,), REVIEWS={PIN(self.record): review}), \
                patch.dict(PUBLIC["PROJECTION"], recipe=None, docker_result=None):
            self.assertEqual(approved(PIN(self.record)), (self.record, self.raw))
            with self.assertRaisesRegex(ValueError, "尚未开放"):
                PUBLIC["fetch"](PIN(self.record), self.work / "out")
        doc = json.loads(self.raw)
        doc["layers"].append(doc["layers"][0])
        extra = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        for bad in (DEBIAN["APPROVED_RELEASES"][0], dict(self.record, package=DEBIAN["PACKAGE"]),
                    dict(self.record, digest="sha256:" + SHA(extra)),
                    dict(self.record, digest="sha256:" + SHA(self.raw.replace(b"ubuntu2404-agent", b"debian13-agent"))),
                    dict(self.record, result=dict(self.result, system_lock_sha256=SEED))):
            with patch.dict(approved.__globals__, APPROVED_RELEASES=(bad,), REVIEWS={PIN(bad): review}), \
                    self.assertRaises(ValueError):
                approved(PIN(bad))

    def test_reject_non_noble_or_unprojected_core(self):
        for result in (DEBIAN["APPROVED_RELEASES"][0]["result"], dict(self.result, distro="debian-13"),
                       dict(self.result, backend="mkosi-v26"), dict(self.result, archive_sha256=SEED)):
            with self.assertRaises(ValueError):
                PUBLIC["manifest"](REV, result, 123, SEED)
        with self.assertRaises(ValueError):
            DEBIAN["manifest"](REV, self.result, 123, SEED)
        for size in (True, 0, (2 << 30) + 1):
            with self.assertRaises(ValueError):
                PUBLIC["manifest"](REV, self.result, size, SEED)

    def push(self, seed, *extra, fixture=False):
        return self.cli("push_public_seed.py", "--seed", seed, "--seed-sha256",
                        SHA(seed.read_bytes()) if seed.exists() else SEED, "--revision", REV,
                        "--core-sha256", CORE, *extra, fixture=fixture)

    def test_refuse_live_push_before_any_credential(self):
        for extra in ([], ["--token-stdin"]):
            result = self.push(self.work / PUBLIC["NAME"], *extra)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("尚未开放 Ubuntu", result.stderr)
        for extra in (["--distro", "debian-13"], ["--token-stdin", "--dry-run"], ["--token", "PRIVATE"],
                      ["--scope", "PRIVATE"], ["--package", "PRIVATE"]):
            result = self.push(self.work / PUBLIC["NAME"], *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("PRIVATE", result.stderr)

    def test_dry_run_snapshot_and_strict_tar(self):
        seed = self.work / PUBLIC["NAME"]
        with tarfile.open(seed, "w:gz") as archive:
            archive.addfile(tarfile.TarInfo("fixture"))
        # 真实投影核验必须拒绝不完整归档；随后仅替换内容核验，以测试快照和清单。
        self.assertEqual(self.push(seed, "--dry-run").returncode, 1)
        result = self.push(seed, "--dry-run", fixture=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已核验私有快照", result.stdout)
        raw = PUBLIC["manifest"](REV, self.result, seed.stat().st_size, SHA(seed.read_bytes()))
        self.assertIn("sha256:" + SHA(raw), result.stdout)
        self.assertIn("ghcr.io/" + PACKAGE, result.stdout)
        other = self.work / DEBIAN["NAME"]
        other.write_bytes(seed.read_bytes())
        self.assertEqual(self.push(other, "--dry-run", fixture=True).returncode, 1)
        with seed.open("ab") as stream:
            stream.write(gzip.compress(b"x" * 512))
        self.assertEqual(self.push(seed, "--dry-run", fixture=True).returncode, 1)
