import hashlib
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCES = runpy.run_path(str(ROOT / "lib/debian_sources.py"))
INVENTORY = SOURCES["inventory"]


class DebianSourcesTest(unittest.TestCase):
    def test_map(self):
        plan = SOURCES["mapping"]()
        self.assertEqual(SOURCES["encode"](plan), SOURCES["MAP"].read_bytes())
        rows = json.loads((SOURCES["AUDIT"] / "debian-core-system.json").read_bytes())["packages"]
        expected = {r["package"]: (r["source"], r["source_version"]) for r in rows if r["origin"] != "docker"}
        direct = [row for row in plan["debian"] if row["binaries"]]
        self.assertEqual(len(direct), len(set(expected.values())))
        self.assertEqual(len(direct), 162)
        self.assertEqual(len(plan["debian"]), 309)
        self.assertTrue(all(row["binaries"] or row.get("referenced_by") for row in plan["debian"]))
        refs = {(r["source"], r["version"]): r["referenced_by"] for r in plan["debian"] if "referenced_by" in r}
        self.assertEqual(len(refs), 147)
        self.assertEqual(sum("Built-Using" in link for link in refs.values()), 9)
        self.assertEqual(sum("Static-Built-Using" in link for link in refs.values()), 126)
        self.assertEqual(sum("X-Cargo-Built-Using" in link for link in refs.values()), 36)
        self.assertEqual(refs["unicode-data", "15.1.0-1"], {"Built-Using": ["libslang2"]})
        self.assertEqual(refs["rust-rustix", "0.38.37-1"], {"Static-Built-Using": ["just"]})
        self.assertEqual(refs["rust-rustix", "0.38.37-4"], {"Static-Built-Using": ["du-dust", "sqv"]})
        self.assertEqual(refs["rustc", "1.85.0+dfsg3-1"]["X-Cargo-Built-Using"], ["ripgrep"])
        gmp = next(row for row in plan["debian"] if row["source"] == "gmp")
        self.assertEqual(gmp["api"], "https://snapshot.debian.org/mr/package/gmp/"
                         "2%3A6.3.0%2Bdfsg-3/srcfiles?fileinfo=1")
        self.assertEqual({name: (r["source"], r["version"]) for r in plan["debian"]
                          for name in r["binaries"]}, expected)
        names = [name for row in plan["debian"] for name in row["binaries"]]
        self.assertEqual(len(plan["docker_separate"]), 5)
        self.assertCountEqual(names + [item["package"] for item in plan["docker_separate"]],
                              [line.split()[0] for line in (ROOT / "lib/system.lock").read_text().splitlines()])

    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="debian-sources.")))
        self.row = dict(source="demo", version="1:2-3", api="api")
        self.plan = dict(debian=[self.row])
        self.directory = self.root / "demo_1:2-3"
        self.name = "demo_2.orig.tar.gz"
        self.dsc = ("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
                    "Source: demo\nVersion: 1:2-3\nFiles:\n " + "0" * 32 + " 3 " + self.name +
                    "\nChecksums-Sha256:\n " + hashlib.sha256(b"abc").hexdigest() + " 3 " + self.name +
                    "\n-----BEGIN PGP SIGNATURE-----\nstub\n-----END PGP SIGNATURE-----\n").encode()

    def transport(self, payload=b"abc"):
        api = dict(package="demo", version="1:2-3", result=[], fileinfo={})
        objects = {}
        for name, data in (("demo_2-3.dsc", self.dsc), (self.name, payload)):
            key = hashlib.sha1(data, usedforsecurity=False).hexdigest()
            objects["https://snapshot.debian.org/file/" + key] = data
            api["result"].append(dict(hash=key))
            api["fileinfo"][key] = [dict(name="alias", size=len(data)), dict(name=name, size=len(data))]
        objects["api"] = json.dumps(api).encode()
        return patch.dict(INVENTORY.__globals__, request=lambda url: io.BytesIO(objects[url]))

    def test_two_names_for_one_snapshot_object(self):
        for line in self.dsc.splitlines():
            if line.endswith(self.name.encode()):
                self.dsc = self.dsc.replace(line, line + b"\n" + line.replace(self.name.encode(), b"alias"))
        with self.transport():
            record = INVENTORY(self.root, self.plan, True)
        self.assertEqual((self.directory / "alias").read_bytes(), b"abc")
        self.assertEqual(record, INVENTORY(self.root, self.plan))

    def test_reuse_and_verify(self):
        with self.transport():
            record = INVENTORY(self.root, self.plan, True)
        with patch.dict(INVENTORY.__globals__, request=lambda url: self.fail(url)):
            self.assertEqual(record, INVENTORY(self.root, self.plan))
            self.assertEqual(record, INVENTORY(self.root, self.plan, True))
            path = self.directory / self.name
            path.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                INVENTORY(self.root, self.plan, True)
            path.unlink()
            path.symlink_to(self.directory / "receipt.json")
            with self.assertRaisesRegex(ValueError, "独立文件"):
                INVENTORY(self.root, self.plan)

    def test_dsc_drift(self):
        with self.transport():
            INVENTORY(self.root, self.plan, True)
        (self.directory / "demo_2-3.dsc").write_bytes(self.dsc.replace(b"stub", b"evil"))
        with self.assertRaisesRegex(ValueError, "回执"):
            INVENTORY(self.root, self.plan)

    def test_external_pin(self):
        with self.transport():
            record = INVENTORY(self.root, self.plan, True)
        manifest = Path(self.enterContext(tempfile.TemporaryDirectory(
            dir=self.root.parent, prefix="debian-sources."))) / "map.json"
        manifest.write_bytes(SOURCES["encode"](self.plan))
        with patch.dict(INVENTORY.__globals__, mapping=lambda: self.plan, MAP=manifest), \
                patch.object(sys, "argv", ["sources", "verify", str(self.root), "--sha256", "0" * 64]), \
                patch.object(sys, "stdout", io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError, "固定摘要"):
                SOURCES["main"]()
            self.assertEqual(out.getvalue(), "")
            sys.argv[-1] = hashlib.sha256(record).hexdigest()
            SOURCES["main"]()
            self.assertEqual(out.getvalue().encode(), record)

    def test_invalid_download_not_promoted(self):
        with self.transport(b"bad"), self.assertRaisesRegex(ValueError, "SHA-256"):
            INVENTORY(self.root, self.plan, True)
        self.assertFalse(list(self.root.iterdir()))

    def test_bad_descriptor(self):
        for data in (self.dsc.replace(b"1:2-3", b"2-3"), self.dsc.replace(b"demo_", b"../"),
                     self.dsc.replace(b"Files:", b"Source: demo\nFiles:"),
                     self.dsc.replace(b"Files:\n", b"Files:\n " + b"0" * 32 + b" 1 missing\n")):
            with self.assertRaises(ValueError):
                SOURCES["dsc_files"](data, self.row)
