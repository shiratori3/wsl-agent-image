from hashlib import sha256
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCES = runpy.run_path(str(ROOT / "lib/noble_sources.py"))
LOAD = SOURCES["load"]


class NobleSourcesTest(unittest.TestCase):
    def setUp(self):
        self.raw, self.records = LOAD()
        self.data = json.loads(self.raw)
        self.groups = self.data["ubuntu"]

    def test_lock_and_mapping(self):
        lock = (ROOT / "lib/system.ubuntu-24.04.lock").read_bytes()
        self.assertEqual(self.data["lock_sha256"], sha256(lock).hexdigest())
        rows = [line.split() for line in lock.decode().splitlines()]
        docker = self.data["docker_separate"]
        self.assertEqual({row["package"] for row in docker}, {
            "containerd.io", "docker-buildx-plugin", "docker-ce", "docker-ce-cli", "docker-compose-plugin"})
        for row in docker:
            name, version, arch, _, digest, url = rows[row["line"] - 1]
            self.assertEqual((name, version, arch, digest), (row["package"], row["version"], "amd64", row["sha256"]))
            self.assertTrue(url.startswith("https://download.docker.com/linux/ubuntu/"))
        packages = [name for group in self.groups for name in group["binaries"]]
        self.assertEqual(len(packages), 549)
        self.assertCountEqual(packages + [row["package"] for row in docker], [row[0] for row in rows])
        self.assertEqual(len({(g["source"], g["version"]) for g in self.groups}), 353)
        self.assertEqual(sum(bool(g["binaries"]) for g in self.groups), 350)
        self.assertEqual({g["source"] for g in self.groups if not g["binaries"]},
                         {"unicode-cldr-core", "unicode-data", "rustc"})
        refs = {g["source"]: g["referenced_by"] for g in self.groups if g["referenced_by"]}
        self.assertEqual(refs, {name: {"Built-Using": users} for name, users in {
            "unicode-cldr-core": ["python-babel-localedata", "python3-babel"], "unicode-data": ["libslang2"],
            "rustc": ["ripgrep"], "apparmor": ["snapd"], "libcap2": ["snapd"], "libseccomp": ["snapd"],
        }.items()})
        self.assertIn("rust-libc (= 0.2.150-1)", self.data["outside_scope"]["ripgrep"]["X-Cargo-Built-Using"])

    def test_records(self):
        self.assertEqual(self.raw, (ROOT / "docs/maintainers/audit/ubuntu2404-core-sources.json").read_bytes())
        self.assertEqual(len(self.records), 1096)
        self.assertEqual(sum(row["size"] for row in self.records), 1258930467)
        paths = [row["path"] for row in self.records]
        self.assertEqual(paths, sorted(set(paths)))
        dates = {("unicode-cldr-core", "41-0.1"): "20231101T000000Z",
                 ("rustc", "1.73.0+dfsg0ubuntu1-0ubuntu1"): "20240101T000000Z"}
        for row in self.records:
            self.assertEqual(set(row), {"path", "url", "source", "version", "size", "sha256"})
            date = dates.get((row["source"], row["version"]), "20261224T000000Z")
            self.assertTrue(row["url"].startswith(f"https://snapshot.ubuntu.com/ubuntu/{date}/pool/"))
            self.assertEqual(row["url"].split("/")[-1], row["path"].split("/")[-1])
            self.assertRegex(row["path"], r"^(direct|built-using)/[a-z0-9+.-]+_(?:[0-9]+%3A)?[\w.+~-]+/[\w.+~-]+$")
            self.assertEqual(row["path"].split("/")[1], row["source"] + "_" + row["version"].replace(":", "%3A"))
            self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")

    def test_pinned_bytes_and_lock(self):
        with patch.object(Path, "read_bytes", return_value=self.raw + b"\n"):
            with self.assertRaisesRegex(ValueError, "清单摘要"):
                LOAD()
        with patch.object(Path, "read_bytes", side_effect=[self.raw, b"debian\n"]):
            with self.assertRaisesRegex(ValueError, "系统锁"):
                LOAD()

    def test_structural_checks_independent_of_pin(self):
        group = self.groups[0]
        item = group["files"][0]
        for target, key, value in (
            (self.data, "distro", "debian-13"),
            (self.data, "docker_separate", []),
            (group, "binaries", ["docker-ce"]),
            (group, "referenced_by", {"Built-Using": ["snapd"]}),
            (group, "index", SOURCES["HISTORICAL"]["unicode-cldr-core", "41-0.1"]),
            (item, "url", item["url"].replace(".com/", ".com.invalid/")),
            (item, "url", item["url"] + "?download"),
            (item, "path", "direct/../payload"),
            (item, "sha256", "a" * 63),
            (item, "size", True),
        ):
            with self.subTest(key=key, value=value), patch.dict(target, {key: value}):
                with self.assertRaises(ValueError):
                    SOURCES["_records"](self.data)
