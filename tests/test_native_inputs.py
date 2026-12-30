"""只读源码锁和合成行；不使用真实缓存。"""

import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
INPUTS = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
inventory = INPUTS["inventory"]


class NativeInputsTests(unittest.TestCase):
    def test_stages(self):
        for stage in ("full", "agent", "system", "apps", "Core", "", None):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                inventory(stage)
        with patch("subprocess.Popen", side_effect=AssertionError), \
                patch("tarfile.open", side_effect=AssertionError), \
                patch("socket.socket", side_effect=AssertionError):
            for stage in ("baseline", "core"):
                files = inventory(stage)
                self.assertEqual(list(files.items()), sorted(inventory(stage).items()))
                for path, digest in files.items():
                    self.assertRegex(path, r"^(?:(?:system|apps|components)/)?[a-zA-Z0-9][\w.+-]*$")
                    self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_baseline(self):
        shell = (ROOT / "build.sh").read_text()
        files = inventory("baseline")
        base = INPUTS["BASE"]
        self.assertIn(f"DEFAULT_BASE='.tmp/debian13-agent-base/{base}'", shell)
        self.assertIn(f"DEFAULT_BASE_SHA256='{files.pop(base)}'", shell)
        self.assertEqual(files.pop("system/docker.asc"),
                         "1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570")
        rows = (ROOT / "lib/system.lock").read_text().splitlines()
        external = [row.split()[4] for row in rows if not row.endswith(" - -")]
        self.assertEqual(len(external), 124)
        self.assertEqual(files, {f"system/{digest}.deb": digest for digest in external})
        with patch.object(Path, "read_bytes", return_value=b"adduser 3.152 all manual - -\n"):
            with self.assertRaisesRegex(ValueError, "摘要"):
                inventory("baseline")

    def test_lock_rows(self):
        digest = "a" * 64
        url = "https://snapshot.debian.org/file/" + "b" * 40
        row = f"pkg 1 all auto {digest} {url}"
        parse = INPUTS["_debs"]
        self.assertEqual(parse((row + "\nbase 2 amd64 manual - -").encode()),
                         {f"system/{digest}.deb": digest})
        for bad in (row + " extra", row.rsplit(" ", 1)[0], row.replace("all", "arm64"),
                    row.replace("auto", "local"), row.replace(digest, digest.upper()),
                    row.replace(digest, "-"), row.replace(url, "-"), row.replace("https:", "http:"),
                    row.replace("pkg", "docker-ce"), row.replace("org/", "org.evil/"),
                    row + "\npkg 2 amd64 manual - -", row + "\nother 2 all auto " + digest + " " + url,
                    row + "\nother 2 all auto " + digest + " " + url[:-1] + "c"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad.encode())

    def test_core(self):
        files = inventory("core")
        inputs = runpy.run_path(str(ROOT / "lib/app_inputs.py"))
        expected = {}
        for role in ("node", "mise", "pnpm", "bun", "uv", "gitstatusd", "lightpanda"):
            expected["apps/" + inputs["NAMES"][role]] = inputs["app"].UPSTREAM_SHA256[role]
        for role in ("mise", "pnpm", "bun", "uv", "uv-apache", "gitstatusd", "p10k", "zinit", "lightpanda"):
            digest = inputs["NOTICES"][role][1]
            expected[f"apps/license-{role}-{digest}.txt"] = digest
        for name in ("gitstatus-v1.5.4-source.tar.gz", inputs["app"].LIBGIT2_SOURCE, inputs["app"].LIGHTPANDA_SOURCE):
            expected["apps/" + name] = inputs["SOURCES"][name][1]
        package = json.loads((ROOT / "components.lock.json").read_bytes())["packages"]["chezmoi"]
        expected["components/" + Path(package["url"]).name] = package["download_sha256"]
        expected["components/chezmoi.LICENSE"] = package["licenses"]["chezmoi.LICENSE"]["sha256"]
        self.assertEqual(files, expected)
        revisions = ("8682ebe560c5c88c0f30e266fc4a6770b06bba77", "35833ea15f14b71dbcebc7e54c104d8d56ca5268")
        self.assertEqual(INPUTS["bundles"](), {f"apps/{rev}.bundle": rev for rev in revisions})

    def test_unsafe_or_duplicate_leaf(self):
        for name in ("../a", "/a", ".", "x/y", "x.bundle", "dup"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                INPUTS["_add"]({"apps/dup": "a" * 64}, "apps", name, "b" * 64)
