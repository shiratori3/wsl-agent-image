"""在临时源码副本中区分签核消费与当前配方生成，不依赖 Git、缓存或远端。"""

import json
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PIN = "8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf"
REVIEW = "docs/maintainers/audit/debian-core-b86471a.json"


def synthetic_review(work, record, raw, sha):
    review = {
        "record": {key: value for key, value in record.items() if key != "review_sha256"},
        "projection_sha256": json.loads(raw)["annotations"]["io.wsl-agent.projection"],
        "docker_notices_sha256": json.loads((ROOT / REVIEW).read_bytes())["docker_notices_sha256"],
        "anonymous_readback": dict(manifest_bytes=len(raw), canonical_match=True, empty_config="sha256:" + sha(b"{}"),
                                   seed_size_and_sha256_match=True, projection_verified=True),
    }
    data = (json.dumps(review, ensure_ascii=False, indent=2) + "\n").encode()
    record["review_sha256"] = sha(data)
    path = work / (record["review_sha256"] + ".json")
    path.write_bytes(data)
    return path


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

    def test_approval_reads_only_immutable_review(self):
        public = self.load()
        read = Path.read_bytes

        def only_review(path):
            self.assertEqual(path, self.root / REVIEW)
            return read(path)

        with patch.object(Path, "read_bytes", only_review), patch.dict(
                public["PROJECTION"], recipe=None, docker_result=None, notices=None):
            record, raw = public["approved"](PIN)
        self.assertEqual(len(raw), 1113)
        self.assertEqual("sha256:" + public["OCI"]["sha"](raw), record["digest"])

    def test_review_must_match_even_with_new_digest(self):
        public = self.load()
        path = self.root / REVIEW
        original = path.read_bytes()
        approved = public["approved"]
        record, _ = approved(PIN)
        for mutate in (
            lambda r: r["record"].update(size=True),
            lambda r: r.update(projection_sha256="0" * 64),
            lambda r: r.update(docker_notices_sha256={}),
            lambda r: r["docker_notices_sha256"].update({"usr/share/doc/docker-ce/NOTICE": "0" * 64}),
            lambda r: r["anonymous_readback"].update(canonical_match=1),
            lambda r: r["anonymous_readback"].update(manifest_bytes=1114),
            lambda r: r["anonymous_readback"].update(empty_config="sha256:" + "0" * 64),
        ):
            review = json.loads(original)
            mutate(review)
            data = (json.dumps(review, ensure_ascii=False, indent=2) + "\n").encode()
            path.write_bytes(data)
            changed = dict(record, review_sha256=public["OCI"]["sha"](data))
            pin = public["PLAN"]["digest"](changed)
            with patch.dict(approved.__globals__, APPROVED_RELEASES=(changed,), REVIEWS={pin: path}), \
                    self.assertRaises(ValueError):
                approved(pin)

    def generation(self, public):
        result = public["PROJECTION"]["docker_result"]("1" * 64)
        return public["manifest"]("a" * 40, result, 123, "2" * 64)

    def assert_generation_changed(self, public, expected):
        try:
            actual = self.generation(public)
        except (ValueError, KeyError):
            return
        self.assertNotEqual(actual, expected)

    def test_optional_component_changes_keep_historical_identity(self):
        path = self.root / "components.lock.json"
        public = self.load()
        original = public["approved"](PIN)
        lock = json.loads(path.read_bytes())
        for key in ("agy", "codex", "mihomo", "zashboard"):
            lock["packages"][key]["version"] = "9.9.9"
        lock["clash_assets"]["Country.mmdb"]["sha256"] = "1" * 64
        path.write_text(json.dumps(lock))
        self.assertEqual(public["approved"](PIN), original)

    def test_component_link_rejected_before_parsing(self):
        public = self.load()
        path = self.root / "components.lock.json"
        target = path.rename(self.root / "invalid.json")
        target.write_text("not json")
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "原生输入审计拒绝"):
            self.generation(public)

    def test_complete_core_component_is_still_live(self):
        path = self.root / "components.lock.json"
        raw = path.read_bytes()
        public = self.load()
        expected = self.generation(public)
        for field in ("version", "member", "license", "release", "url", "sha256", "download_sha256",
                      "licenses", "extra", "missing", "unknown"):
            with self.subTest(field=field):
                lock = json.loads(raw)
                packages = lock["packages"]
                if field == "missing":
                    del packages["chezmoi"]
                elif field == "unknown":
                    packages["new"] = {}
                elif field == "licenses":
                    packages["chezmoi"]["licenses"]["chezmoi.LICENSE"]["url"] += ".invalid"
                else:
                    packages["chezmoi"][field] = "altered"
                path.write_text(json.dumps(lock))
                self.assert_generation_changed(public, expected)
        path.write_bytes(raw.replace(b'"chezmoi":', b'"chezmoi": {}, "chezmoi":', 1))
        self.assert_generation_changed(public, expected)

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
            with self.assertRaisesRegex(ValueError, "未登记"):
                approved(public["PLAN"]["digest"](changed))

    def test_swapped_bundle_roles_are_rejected(self):
        bundles = runpy.run_path(str(self.root / "lib/native_inputs.py"))["bundles"]
        original = bundles()
        public = self.load()
        expected = self.generation(public)
        with (self.root / "assets/apps/provision.py").open("a") as stream:
            stream.write('\nCOMMITS["zinit"], COMMITS["p10k"] = COMMITS["p10k"], COMMITS["zinit"]\n')
        self.assertEqual(bundles(), original)
        self.assert_generation_changed(public, expected)

    def test_build_changes_affect_generation_only(self):
        public = self.load()
        approved = public["approved"]
        generated = self.generation(public)
        path = self.root / "build.sh"
        script = path.read_bytes()
        expected = approved(PIN)
        for changed in (script + b"\n", script.replace(b"security.capability", b"*"),
                        script.replace(b"AGENT_DISTRO=debian-13", b"AGENT_DISTRO=ubuntu-24.04"),
                        script.replace(b" --xattrs --xattrs-include=security.capability", b"")):
            self.assertNotEqual(script, changed)
            path.write_bytes(changed)
            self.assertEqual(approved(PIN), expected)
            self.assert_generation_changed(public, generated)
        path.write_bytes(script)
        self.assertEqual(approved(PIN), expected)

    def test_review_must_be_original_independent_file(self):
        approved = self.load()["approved"]
        path = self.root / REVIEW
        data = path.read_bytes()
        path.write_bytes(data + b"\n")
        with self.assertRaisesRegex(ValueError, "审核文件摘要"):
            approved(PIN)
        path.write_bytes(data)
        target = path.rename(self.root / "other.json")
        path.symlink_to(target)
        with self.assertRaises(ValueError):
            approved(PIN)
        path.unlink()
        path.hardlink_to(target)
        with self.assertRaises(ValueError):
            approved(PIN)

    def test_live_inputs_bind_generation_only(self):
        public = self.load()
        expected = public["approved"](PIN)
        generated = self.generation(public)
        for name, extra in (
            ("lib/system.lock", b"\n"), ("assets/lean/help.txt", b"\n"),
            ("lib/targets.py", b"\n"),
            ("lib/public_projection.py", b"\n"), ("lib/native_plan.py", b"\n"),
            ("assets/docker-notices/docker-ce/NOTICE", b"\n"),
            ("image.py", b"\n"),
            ("lib/app_inputs.py", b'\nNAMES["mise"] = "other.tar.gz"\n'),
            ("assets/apps/provision.py", b'\nCOMMITS["zinit"] = "a" * 40\n'),
        ):
            with self.subTest(name=name):
                path = self.root / name
                data = path.read_bytes()
                try:
                    path.write_bytes(data + extra)
                    self.assertEqual(public["approved"](PIN), expected)
                    self.assert_generation_changed(public, generated)
                finally:
                    path.write_bytes(data)
