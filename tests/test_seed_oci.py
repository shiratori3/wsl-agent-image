"""用合成字节检查 OCI 与独立摘要的绑定；不操作仓库包或真实凭据。"""

import gzip
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
S = runpy.run_path(str(ROOT / "lib/seed_oci.py"))
CLI = runpy.run_path(str(ROOT / "scripts/pull_seed.py"))
SHA = S["sha"]
DISTRO = "debian-13"
REV = "a" * 40


class SeedTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="oci.")))
        self.out = self.work / "pull"
        self.registry = Mock()
        self.setup_seed(DISTRO)

    def setup_seed(self, distro):
        system = b"offline system"
        self.meta = S["BASE"]["manifest"](distro, SHA(system))
        self.core = b"offline core"
        self.hashes = list(map(SHA, (self.meta, system, self.core)))
        self.sizes = list(map(len, (self.meta, system, self.core)))
        self.raw = S["encode"](distro, REV, self.hashes, self.sizes)
        self.registry.manifest.return_value = self.raw
        self.args = (distro, REV, "sha256:" + SHA(self.raw), SHA(self.meta))

    def test_recipe_targets_and_valid_manifest(self):
        self.assertNotEqual(S["recipe"](DISTRO), S["recipe"]("ubuntu-24.04"))
        for distro in (DISTRO, "ubuntu-24.04"):
            self.setup_seed(distro)
            layers = S["decode"](self.raw, *self.args, SHA(self.core))
            self.assertEqual([d["digest"][7:] for d in layers], self.hashes)
            self.assertEqual(layers[-1]["annotations"]["org.opencontainers.image.title"], S["core_name"](distro))
        with self.assertRaises(ValueError):
            S["recipe"]("../debian")

    def test_external_values_not_inferred_from_registry(self):
        for index, wrong in enumerate(("ubuntu-24.04", "e" * 40, "sha256:" + "1" * 64, "2" * 64, "3" * 64)):
            values = [*self.args, SHA(self.core)]
            values[index] = wrong
            with self.assertRaises(ValueError):
                S["decode"](self.raw, *values)
        for bad in ("latest", "sha256:" + "A" * 64, "sha256:" + "a" * 63, "a" * 64, "", None):
            with self.assertRaises(ValueError):
                S["fetch_baseline"](self.registry, DISTRO, REV, bad, SHA(self.meta), self.out)
        self.assertFalse(self.registry.mock_calls)

    def test_reject_even_if_oci_digest_matches(self):
        def reject(raw):
            with self.assertRaises(ValueError):
                S["decode"](raw, DISTRO, REV, "sha256:" + SHA(raw), SHA(self.meta))
        reject(self.raw.replace(b'"schemaVersion":2', b'"schemaVersion":1,"schemaVersion":2'))
        for change in (
            lambda x: x["layers"].reverse(),
            lambda x: x["layers"].append(x["layers"][0]),
            lambda x: x["layers"][1].update(urls=["https://invalid.invalid/"]),
            lambda x: x["layers"][1].update(digest="sha256:" + "f" * 64),
            lambda x: x["layers"][2].update(size=True),
            lambda x: x["layers"][2].update(size=2**40),
            lambda x: x["layers"][2]["annotations"].update({"org.opencontainers.image.title": "../../escape"}),
            lambda x: x["annotations"].update({"io.wsl-agent.source": "fork/repo"}),
            lambda x: x["annotations"].update({"io.wsl-agent.recipe": "a" * 64}),
            lambda x: x["config"].update(data="payload"),
        ):
            doc = json.loads(self.raw)
            change(doc)
            reject(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode())

    def test_only_core_and_locked_verify(self):
        self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(self.core)
        image = Mock()
        with patch.object(runpy, "run_path", return_value={"verify_image": image}):
            S["fetch"](self.registry, *self.args, self.out, core_sha=SHA(self.core))
        self.registry.download.assert_called_once()
        self.assertEqual(self.registry.download.call_args.args[0], "sha256:" + SHA(self.core))
        image.assert_called_once()
        self.assertEqual(image.call_args.kwargs, {"locked": True})
        seed = self.out / S["core_name"](DISTRO)
        self.assertEqual(list(self.out.iterdir()), [seed])
        self.assertEqual(seed.read_bytes(), self.core)
        self.assertEqual(seed.stat().st_mode & 0o777, 0o600)

    def test_no_output_on_corruption_or_failed_lock(self):
        for content in (b"corrupted", self.core):
            self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(content)
            with patch.object(runpy, "run_path", return_value={"verify_image": Mock(side_effect=ValueError)}):
                with self.assertRaises(ValueError):
                    S["fetch"](self.registry, *self.args, self.out, core_sha=SHA(self.core))
            self.assertEqual(list(self.work.iterdir()), [])
        self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(b"not the baseline")
        with self.assertRaises(ValueError):
            S["fetch_baseline"](self.registry, *self.args, self.out)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_no_overwrite_even_during_transfer(self):
        self.work.chmod(0o755)
        with self.assertRaises(ValueError):
            S["private_parent"](self.out)
        self.work.chmod(0o700)
        self.out.symlink_to(self.work)
        for target in (self.out, self.out / "child"):
            with self.assertRaises(ValueError):
                S["fetch_baseline"](self.registry, *self.args, target)
        self.assertFalse(self.registry.mock_calls)
        self.out.unlink()
        with self.assertRaises(ValueError):
            with S["staging"](self.out) as directory:
                (directory / "new").touch()
                self.out.mkdir()
                (self.out / "old").touch()
        self.assertEqual(list(self.out.iterdir()), [self.out / "old"])

    def test_replaced_parent_is_neither_published_into_nor_cleaned(self):
        parent = self.work / "original"
        parent.mkdir(mode=0o700)
        moved = self.work / "renamed"
        with self.assertRaises(ValueError):
            with S["staging"](parent / "seed") as directory:
                parent.rename(moved)
                parent.mkdir(mode=0o700)
                (parent / "other").touch()
                (directory / "test").touch()
        self.assertEqual(list(moved.iterdir()), [])
        self.assertEqual(list(parent.iterdir()), [parent / "other"])

    def test_upload_exact_files_and_readback(self):
        bl = self.work / "baseline"
        bl.mkdir()
        (bl / "baseline.json").write_bytes(self.meta)
        (bl / "system.tar.gz").write_bytes(b"offline system")
        seed = self.work / S["core_name"](DISTRO)
        seed.write_bytes(self.core)
        args = (self.registry, DISTRO, REV, bl, SHA(self.meta), seed, SHA(self.core))
        with self.assertRaises(gzip.BadGzipFile):
            S["publish"](*args)
        self.assertFalse(self.registry.mock_calls)
        blobs = []
        self.registry.upload.side_effect = lambda digest, size, path: blobs.append(path.read_bytes())
        self.registry.publish.return_value = self.args[2]
        with patch.dict(S["BASE"]["verify"].__globals__, inspect_archive=Mock()), patch.object(
                runpy, "run_path", return_value={"verify_image": Mock()}):
            result = S["publish"](*args)
            self.assertEqual(blobs, [b"{}", self.meta, b"offline system", self.core])
            self.assertEqual(result["digest"], self.args[2])
            self.registry.manifest.return_value = b"{}"
            with self.assertRaises(ValueError):
                S["publish"](*args)

    def test_cli_no_plaintext_fallback_or_network_on_invalid_input(self):
        with patch("getpass.getpass", return_value="ghp_fake"):
            self.assertEqual(CLI["read_token"](False), "ghp_fake")
        with patch.object(sys, "stdin", io.StringIO()), patch.object(os, "fstat", return_value=Mock(st_mode=0o100600)):
            with self.assertRaises(ValueError):
                CLI["read_token"](True)
        cmd = [sys.executable, "-IB", "scripts/pull_seed.py", "--distro", DISTRO, "--revision", REV,
               "--digest", "latest", "--baseline-sha256", SHA(self.meta), "--seed-sha256", SHA(self.core),
               "--package-id", "123", "--output", str(self.out), "--token-stdin"]
        result = subprocess.run(cmd, cwd=ROOT, input=b"fake-test-only", capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"fake-test-only", result.stdout + result.stderr)
        self.assertFalse(self.out.exists())
        error = io.StringIO()
        with patch.object(sys, "argv", [*cmd[2:], "--token", "ghp_fixture"]), \
                patch.object(sys, "stderr", error), self.assertRaises(SystemExit):
            CLI["main"]()
        self.assertNotIn("ghp_fixture", error.getvalue())

    def test_colab_cells_and_private_package_id(self):
        doc = (ROOT / "docs/maintainers/SEEDS.md").read_text()
        pull, assemble = re.findall(r"```python\n(.*?)\n```", doc, re.S)
        (self.work / "scripts").mkdir()
        (self.work / "scripts/pull_seed.py").touch()
        for distro in (DISTRO, "ubuntu-24.04"):
            self.setup_seed(distro)
            answers = [distro, "123", *self.args[1:], SHA(self.core)]
            namespace = {}
            with patch("builtins.input", side_effect=answers), patch("getpass.getpass", return_value="ghp_fixture"), \
                    patch.object(tempfile, "mkdtemp", return_value=str(self.work)), \
                    patch.object(subprocess, "run") as call, patch("builtins.print"), \
                    patch.object(Path, "cwd", return_value=self.work):
                exec(compile(pull, "SEEDS.md", "exec"), namespace)
                cmd = call.call_args.args[0]
                self.assertEqual(call.call_args.kwargs["input"], b"ghp_fixture")
                self.assertNotIn("ghp_fixture", repr(cmd) + repr(call.call_args.kwargs["env"]))
                self.assertEqual(cmd[:3], [sys.executable, "-IB", "scripts/pull_seed.py"])
                with patch.object(os, "getuid", return_value=0), self.assertRaises(RuntimeError):
                    exec(compile(assemble, "SEEDS.md", "exec"), namespace)
                with patch.object(os, "getuid", return_value=1000), patch.object(os, "geteuid", return_value=1000):
                    exec(compile(assemble, "SEEDS.md", "exec"), namespace)
                self.assertEqual(call.call_count, 3)
                for entry in call.call_args_list[1:]:
                    self.assertNotIn("ghp_fixture", repr(entry))
                    self.assertIn(distro, entry.args[0])
                    self.assertIn(S["core_name"](distro), " ".join(entry.args[0]))
            registry = Mock()
            code = CLI["main"].__globals__
            with patch.object(sys, "argv", cmd[2:]), patch.object(os, "umask"), \
                    patch.object(sys, "flags", Mock(isolated=True, dont_write_bytecode=True)), \
                    patch.dict(code, read_token=Mock(return_value="ghp_fixture")), \
                    patch.object(runpy, "run_path", return_value={"Registry": registry}), \
                    patch.dict(code["OCI"], fetch=Mock()), patch("builtins.print"):
                registry.return_value.package_id = 124
                with self.assertRaises(ValueError):
                    CLI["main"]()
                code["OCI"]["fetch"].assert_not_called()
                registry.return_value.package_id = 123
                CLI["main"]()
                registry.assert_called_with(S["PACKAGE"], "shiratori3", "ghp_fixture", readonly_pat=True)
                code["OCI"]["fetch"].assert_called_once_with(registry.return_value, *self.args, self.work / "seed",
                                                            core_sha=SHA(self.core))
