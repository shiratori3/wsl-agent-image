"""核对离线清单、选材边界和内嵌许可提取，不依赖缓存。"""

import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AUDIT = runpy.run_path(str(ROOT / "lib/audit_debian_core_apps.py"))
REPORT = json.loads((ROOT / "docs/maintainers/audit/debian-core-apps.json").read_bytes())


class CoreAppAuditTests(unittest.TestCase):
    def test_projection_excludes_recorded_core_installs(self):
        projection = runpy.run_path(str(ROOT / "lib/public_projection.py"))
        image = projection["image_module"]()
        roots = projection["roots"](image)
        self.assertEqual(set(REPORT["assembly_only"]), (image["PLAN"]["roles"] - {"licenses"}) | {"chezmoi"})
        paths = {row["installed"] for group in ("ordinary", "git_evidence_only")
                 for row in REPORT[group].values()}
        paths.update(path for group in REPORT["additional_installs"].values() for path in group)
        paths.update(str(AUDIT["DOC"] / name) for name in ("node.txt", "SHA256SUMS"))
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(projection["TREE"]["_selected"](path.removeprefix("/"), roots))

    def test_locked_selection(self):
        rows = AUDIT["selection"]()
        self.assertEqual(set(rows), set(REPORT["ordinary"]))
        for key, row in rows.items():
            self.assertFalse(key.endswith(".bundle"))
            for field, value in row.items():
                self.assertEqual(REPORT["ordinary"][key][field], value)
        for role, spec in AUDIT["GIT"].items():
            item = REPORT["git_evidence_only"][role]
            self.assertEqual(item["experiment_sha256"], AUDIT["EXPERIMENT"][spec["commit"]])
            for field, value in spec.items():
                self.assertEqual(item[field], value)
        self.assertEqual(REPORT["status"], "review-required")
        self.assertEqual(REPORT["public_seed_roles"], [])
        self.assertEqual(set(REPORT["assembly_only"]), AUDIT["TARGETS"].keys())
        self.assertEqual({r["kind"] for r in rows.values() if r["role"] == "lightpanda"},
                         {"payload", "source", "notice"})

    def test_reject_bundle_before_open_and_reject_wrong_digest(self):
        with self.assertRaisesRegex(ValueError, "bundle"):
            AUDIT["read_locked"](ROOT / "absent.bundle", "0" * 64)
        with self.assertRaisesRegex(ValueError, "摘要"):
            AUDIT["read_locked"](ROOT / "components.lock.json", "0" * 64)

    def test_node_evidence(self):
        root = f"node-v{AUDIT['APP'].NODE}-linux-x64"
        text = b"- Example, located at deps/example, is licensed as follows:\n"
        files = {"LICENSE": text, "lib/node_modules/npm/LICENSE.md": b"example"}
        for name in ("npm", "corepack"):
            files[f"lib/node_modules/{name}/package.json"] = json.dumps(dict(name=name, version="1")).encode()
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:xz") as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(f"{root}/{name}")
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        evidence = AUDIT["inspect_tar"](stream.getvalue(), "node")
        self.assertEqual(evidence["license_sha256"], hashlib.sha256(text).hexdigest())
        self.assertEqual(evidence["sections"], ["Example"])
        self.assertEqual(evidence["no_adjacent_notice"], ["corepack@1"])

    def test_recorded_source_gap(self):
        rows = REPORT["ordinary"]
        build = rows["apps/gitstatus-v1.5.4-source.tar.gz"]["archive"]["build_info"]
        self.assertNotEqual(build["libgit2_sha256"], rows["apps/" + AUDIT["APP"].LIBGIT2_SOURCE]["sha256"])
