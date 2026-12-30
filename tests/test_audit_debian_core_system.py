import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AUDIT = runpy.run_path(str(ROOT / "lib/audit_debian_core_system.py"))


class SystemEvidenceTest(unittest.TestCase):
    def test_embedded_source_fields(self):
        fields = AUDIT["records"](
            "Package: demo\nVersion: 1\nArchitecture: amd64\nBuilt-Using: first (= 1:2.0-3),\n"
            " second (= 2~rc1)\nDescription: demo\n Built-Using: ignored\n"
        )["demo"]
        row = AUDIT["identify"](fields, "demo", "1", "amd64", False)
        self.assertEqual(list(AUDIT["built_sources"](row["built_using"])),
                         [(("first", "1:2.0-3"), "Built-Using"), (("second", "2~rc1"), "Built-Using")])
        for bad in ("first", "first (>= 1)", "first (= ../x)", "first (= 1), first (= 1)", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                AUDIT["identify"](dict(fields, **{"Built-Using": bad}), "demo", "1", "amd64", False)
        with self.assertRaises(ValueError):
            AUDIT["records"]("Package: demo\nOther-Built-Using: first (= 1)")

    def test_identity_and_source(self):
        fields = AUDIT["records"](
            "Package: demo\nVersion: 1+b1\nArchitecture: amd64\nStatus: install ok installed\n"
            "Source: origin (1)\nDescription: demo\n Source: ignored\n"
        )["demo"]
        identify = AUDIT["identify"]
        self.assertEqual(identify(fields, "demo", "1+b1", "amd64", True),
                         dict(source="origin", source_version="1", source_basis="explicit"))
        for args in (("other", "1+b1", "amd64"), ("demo", "1", "amd64"), ("demo", "1+b1", "all")):
            with self.assertRaises(ValueError):
                identify(fields, *args, True)
        del fields["Source"]
        fields["Status"] = "deinstall ok config-files"
        with self.assertRaises(ValueError):
            identify(fields, "demo", "1+b1", "amd64", True)
        self.assertEqual(identify(fields, "demo", "1+b1", "amd64", False)["source_basis"], "binary")

    def test_stream_and_shared_document(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            link = tarfile.TarInfo("./usr/share/doc/demo")
            link.type, link.linkname = tarfile.SYMTYPE, "shared"
            archive.addfile(link)
            member = tarfile.TarInfo("./usr/share/doc/shared/copyright")
            member.size = 3
            archive.addfile(member, io.BytesIO(b"abc"))
        stream.seek(0)
        _, files = AUDIT["scan"](stream)
        resolve = AUDIT["resolve"]
        path = "/usr/share/doc/demo/copyright"
        evidence = resolve(path, files)
        self.assertEqual(evidence["sha256"], hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(evidence["links"][0]["symlink"], "shared")
        del files[evidence["path"]]
        self.assertIn("missing", resolve(path, files))
        files["/usr/share/doc/shared"] = {"symlink": "demo"}
        with self.assertRaises(ValueError):
            resolve(path, files)

    def test_checked_in_evidence_matches_lock_without_cache(self):
        data = (ROOT / "docs/maintainers/audit/debian-core-system.json").read_text()
        report = json.loads(data)
        self.assertEqual(AUDIT["render"](report) + "\n", data)
        lock = (ROOT / "lib/system.lock").read_bytes()
        self.assertEqual(hashlib.sha256(lock).hexdigest(), report["lock_sha256"])
        rows = report["packages"]
        self.assertEqual({r["package"] for r in rows if "built_using" in r},
                         {"du-dust", "just", "libslang2", "python3-bcrypt", "ripgrep", "sqv"})
        for i, (line, row) in enumerate(zip(lock.decode().splitlines(), rows, strict=True), 1):
            self.assertEqual(i, row["line"])
            self.assertEqual(line.split(), [row["package"], row["version"], row["arch"],
                                            row["mark"], row.get("sha256", "-"), row.get("url", "-")])
        self.assertEqual({r["package"] for r in rows if "missing" in r["copyright"]},
                         AUDIT["NATIVE"]["DOCKER"] - {"containerd.io"})
        self.assertEqual(report["counts"], dict(wsl=132, snapshot=119, docker=5,
                                                direct=245, linked=7, missing=4))
        marks = {row["package"]: row["mark"] for row in rows}
        self.assertEqual(marks["libatomic1"], "manual")
        self.assertFalse({"chromium", "chromium-common", "chromium-sandbox", "libopenh264-8"} & marks.keys())
