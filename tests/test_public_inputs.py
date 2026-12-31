"""公开原件选材只用仓库锁和内存中的合成源码，不依赖真实缓存。"""

import base64
import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import unittest
from unittest.mock import patch


LIB = Path(__file__).resolve().parents[1] / "lib"
PUBLIC = runpy.run_path(str(LIB / "public_inputs.py"))
INPUTS = PUBLIC["INPUTS"]
inventory = PUBLIC["inventory"]
npm_inventory = PUBLIC["npm_inventory"]
TARGET = INPUTS["BETTER_SOURCE"] + "/package-lock.json"


def archive(*entries):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as stream:
        for name, data, kind in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.type = kind
            stream.addfile(member, io.BytesIO(data))
    return result.getvalue()


def pinned(source):
    return patch.dict(INPUTS, BETTER_SHA256=hashlib.sha256(source).hexdigest())


def plugin():
    # 仓库两份生产锁合并后为 836 份；合成另外 46 份，另加跨锁重复和非生产项。
    packages = {"": {"name": "better-paseo", "version": "1.12.0"}}
    for i in range(46):
        name = f"fixture-{i}"
        packages["node_modules/" + name] = {
            "version": "1", "resolved": f"https://registry.npmjs.org/{name}/-/{name}-1.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(name.encode()).digest()).decode()}
    root = json.loads((INPUTS["LOCKS"] / "paseo/package-lock.json").read_bytes())["packages"]
    key = "node_modules/@getpaseo/cli"
    packages[key] = root[key]
    packages["node_modules/fixture-0/node_modules/fixture-1"] = packages["node_modules/fixture-1"]
    packages["node_modules/ignored"] = {
        **root[key], "dev": True, "resolved": "https://registry.npmjs.org/ignored/-/ignored-1.tgz",
        "version": "1", "integrity": "sha512-" + base64.b64encode(bytes(64)).decode()}
    return {"lockfileVersion": 3, "packages": packages}


def source_for(lock):
    return archive((TARGET, json.dumps(lock).encode(), tarfile.REGTYPE),
                   (INPUTS["BETTER_SOURCE"] + "/tools/package-lock.json", b"invalid", tarfile.REGTYPE))


class PublicInputsTests(unittest.TestCase):
    def test_opencode_release_and_license(self):
        name = "apps/opencode-v2.6.7-linux-x64.tar.gz"
        license_sha = "625f0f619133f89bbbb2abe37369613dfa1885eba1e50d02170deb62bb42cb6b"
        for profile in ("agent", "full"):
            files = inventory(profile)
            self.assertEqual(files[name], (
                "https://github.com/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-x64.tar.gz",
                "528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217"))
            self.assertEqual(files[f"apps/license-opencode-{license_sha}.txt"],
                             ("https://raw.githubusercontent.com/anomalyco/opencode/v2.6.7/LICENSE", license_sha))
        self.assertFalse(any("opencode" in key for key in inventory("core")))

    def test_profiles(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch("socket.socket", side_effect=AssertionError):
            core, agent, full = (inventory(name) for name in ("core", "agent", "full"))
        self.assertEqual((len(core), len(agent), len(full)), (21, 28, 62))
        self.assertLess(core.items(), agent.items())
        self.assertLess(agent.items(), full.items())
        self.assertEqual({k: digest for k, (_, digest) in core.items()}, PUBLIC["NATIVE"]["inventory"]("core"))
        self.assertIn("components/codex.NOTICE", agent)
        self.assertIn("components/Country.mmdb", full)
        self.assertEqual(full[PUBLIC["BETTER_PATH"]], (INPUTS["BETTER_URL"], INPUTS["BETTER_SHA256"]))
        self.assertEqual(sum(name.startswith("apps/astrlink-") for name in full), 6)
        self.assertEqual(len(PUBLIC["SKILLS"]), 28)
        self.assertEqual(sum(name.startswith("skills/") for name in full), 3)
        for spec in PUBLIC["SKILLS"].values():
            self.assertIs(spec["bundle"], True)
            self.assertEqual(full[f"skills/{spec['commit']}.tar.gz"],
                             (f"https://codeload.github.com/{spec['repo']}/tar.gz/{spec['commit']}",
                              spec["source_sha256"]))
        self.assertEqual(list(full), sorted(full))
        for path, (url, digest) in full.items():
            self.assertRegex(path, r"^(apps|components|skills)/[a-zA-Z0-9][a-zA-Z0-9._+-]*$")
            self.assertFalse(path.endswith(".bundle"))
            self.assertTrue(url.startswith("https://"))
            self.assertRegex(digest, "^[0-9a-f]{64}$")
        for profile in ("Core", "baseline", None):
            with self.assertRaises(ValueError):
                inventory(profile)

    def test_git_sources(self):
        bundles = PUBLIC["bundles"]()
        self.assertEqual({k: rev for k, (_, rev) in bundles.items()}, PUBLIC["NATIVE"]["bundles"]())
        self.assertEqual({url for url, rev in bundles.values()}, {
            "https://github.com/zdharma-continuum/zinit.git", "https://github.com/romkatv/powerlevel10k.git"})

    def test_bad_locks(self):
        for mapping, key, value in ((INPUTS["NAMES"], "node", "../node"),
                                    (INPUTS["NAMES"], "node", INPUTS["NAMES"]["bun"]),
                                    (INPUTS["URLS"], "node", "https://nodejs.org.evil/abc"),
                                    (INPUTS["app"].UPSTREAM_SHA256, "node", "a" * 63),
                                    (PUBLIC["SKILLS"]["algorithmic-art"], "source_sha256", "a" * 64)):
            with self.subTest(key=key), patch.dict(mapping, {key: value}), self.assertRaises(ValueError):
                inventory("full")

    def test_only_exact_unique_regular_lock(self):
        entry = (TARGET, b"{}", tarfile.REGTYPE)
        for entries in ((entry, entry), (("./" + TARGET, b"{}", tarfile.REGTYPE),),
                        ((TARGET, b"", tarfile.SYMTYPE),), ((TARGET, b"", tarfile.LNKTYPE),),
                        ((TARGET, bytes(PUBLIC["LOCK_LIMIT"] + 1), tarfile.REGTYPE),)):
            source = archive(*entries)
            with pinned(source), self.assertRaisesRegex(ValueError, "锁文件"):
                npm_inventory(source)
        with patch("tarfile.open", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "SHA-256"):
            npm_inventory(b"not the pinned archive")

    def test_wrong_plugin_version(self):
        lock = plugin()
        lock["packages"][""]["version"] = "1.11.0"
        source = source_for(lock)
        with pinned(source), self.assertRaisesRegex(ValueError, "版本错误"):
            npm_inventory(source)

    def test_npm_selection(self):
        source = source_for(plugin())
        with pinned(source), patch("subprocess.Popen", side_effect=AssertionError), \
                patch("socket.socket", side_effect=AssertionError), \
                patch("tarfile.TarFile.extractall", side_effect=AssertionError):
            files = npm_inventory(source)
        self.assertEqual(len(files), 882)
        self.assertEqual(len({digest for _, digest in files.values()}), 882)
        self.assertEqual(sum("/fixture-" in url for url, _ in files.values()), 46)
        for path, (url, digest) in files.items():
            self.assertTrue(url.startswith("https://registry.npmjs.org/"))
            self.assertNotIn("/ignored/", url)
            self.assertRegex(digest, "^[0-9a-f]{128}$")
            self.assertEqual(path, f"apps/npm/_cacache/content-v2/sha512/{digest[:2]}/{digest[2:4]}/{digest[4:]}")

    def test_npm_lock_tampering(self):
        source = source_for({"lockfileVersion": 2, "packages": {}})
        with pinned(source), self.assertRaisesRegex(ValueError, "锁格式"):
            npm_inventory(source)
        for change in ({"resolved": "https://registry.npmjs.org.evil/pkg.tgz"},
                       {"resolved": "https://registry.npmjs.org/other/-/other-1.tgz"},
                       {"integrity": "sha1-invalid"}, {"integrity": "sha512-" + "A" * 85 + "B=="},
                       {"link": True}, {"dev": True}):
            lock = plugin()
            lock["packages"]["node_modules/fixture-0"].update(change)
            source = source_for(lock)
            with self.subTest(change=change), pinned(source), self.assertRaises(ValueError):
                npm_inventory(source)
        source = source_for(plugin())
        with pinned(source), patch.dict(INPUTS["app"].NPM_INTEGRITY, {"@getpaseo/cli": "invalid"}), \
                self.assertRaisesRegex(ValueError, "上游版本或摘要"):
            npm_inventory(source)


if __name__ == "__main__":
    unittest.main()
