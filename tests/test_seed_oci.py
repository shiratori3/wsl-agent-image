"""用合成字节检查 OCI 与独立摘要的绑定；不操作仓库包或真实凭据。"""

import gzip
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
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
        self.receipt = S["CoreReceipt"]("workflow", S["recipe"](distro), SHA(self.core))
        self.local = S["CoreReceipt"]("local", self.receipt.recipe, SHA(self.core), self.hashes[1])

    def test_recipe_targets_and_valid_manifest(self):
        self.assertNotEqual(S["recipe"](DISTRO), S["recipe"]("ubuntu-24.04"))
        for distro in (DISTRO, "ubuntu-24.04"):
            self.setup_seed(distro)
            layers = S["decode"](self.raw, *self.args, receipt=self.receipt)
            self.assertEqual([d["digest"][7:] for d in layers], self.hashes)
            self.assertEqual(layers[-1]["annotations"]["org.opencontainers.image.title"], S["core_name"](distro))
        with self.assertRaises(ValueError):
            S["recipe"]("../debian")

    def test_external_values_not_inferred_from_registry(self):
        for index, wrong in enumerate(("ubuntu-24.04", "e" * 40, "sha256:" + "1" * 64, "2" * 64, "3" * 64)):
            values = [*self.args, SHA(self.core)]
            values[index] = wrong
            with self.assertRaises(ValueError):
                receipt = S["CoreReceipt"]("workflow", self.receipt.recipe, values[-1])
                S["decode"](self.raw, *values[:-1], receipt=receipt)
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
            S["fetch"](self.registry, *self.args, self.out, receipt=self.receipt)
        self.registry.download.assert_called_once()
        self.assertEqual(self.registry.download.call_args.args[0], "sha256:" + SHA(self.core))
        image.assert_called_once()
        self.assertEqual(image.call_args.kwargs, {"locked": True, "seed_input": True})
        seed = self.out / S["core_name"](DISTRO)
        self.assertEqual(list(self.out.iterdir()), [seed])
        self.assertEqual(seed.read_bytes(), self.core)
        self.assertEqual(seed.stat().st_mode & 0o777, 0o600)

    def test_local_core_does_not_grant_ci_baseline_reuse(self):
        for distro in (DISTRO, "ubuntu-24.04"):
            self.setup_seed(distro)
            raw = S["encode"](distro, REV, self.hashes, self.sizes, local=True)
            self.registry.manifest.return_value = raw
            args = (distro, REV, "sha256:" + SHA(raw), SHA(self.meta))
            with self.assertRaises(ValueError):
                S["fetch_baseline"](self.registry, *args, self.out)
            self.registry.download.assert_not_called()
            for marker in (b'"remote"', b'"local","io.wsl-agent.workflow":"fake"'):
                bad = raw.replace(b'"local"', marker)
                with self.assertRaises(ValueError):
                    S["decode"](bad, distro, REV, "sha256:" + SHA(bad), SHA(self.meta), receipt=self.local)
            self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(self.core)
            with patch.object(runpy, "run_path", return_value={"verify_image": Mock()}):
                S["fetch"](self.registry, *args, self.work / distro, receipt=self.local)
            self.registry.download.assert_called_once()
            self.assertEqual((self.work / distro / S["core_name"](distro)).read_bytes(), self.core)
            self.registry.reset_mock()

    def test_core_receipts_survive_recipe_changes_but_not_for_ci_or_publish(self):
        current = S["BASE"]["manifest"]
        for distro in (DISTRO, "ubuntu-24.04"):
            with patch.dict(S["BASE"], manifest=lambda d, h: current(d, h) + b"\n"):
                self.setup_seed(distro)
                raw = S["encode"](distro, REV, self.hashes, self.sizes, local=True)
            for data, receipt in ((raw, self.local), (self.raw, self.receipt)):
                args = (data, distro, REV, "sha256:" + SHA(data), self.hashes[0])
                with patch.dict(S["BASE"], manifest=Mock(side_effect=AssertionError)):
                    self.assertEqual(S["decode"](*args, receipt=receipt), json.loads(data)["layers"])
                with self.assertRaises(ValueError):
                    S["decode"](*args)
                with self.assertRaises(ValueError):
                    S["encode"](distro, REV, self.hashes, self.sizes, local=receipt == self.local)

    def test_fixed_local_v1_receipt(self):
        # 固定 v1 线格式，不调用生产编码器，也不记录真实私有制品信息。
        raw = (
            '{"annotations":{"io.wsl-agent.package":"shiratori3/wsl-agent-image-seeds",'
            '"io.wsl-agent.publisher":"local","io.wsl-agent.recipe":"' + '5' * 64 + '",'
            '"io.wsl-agent.source":"shiratori3/wsl-agent-image","io.wsl-agent.target":"debian-13/amd64/core",'
            '"org.opencontainers.image.revision":"' + '1' * 40 + '"},'
            '"artifactType":"application/vnd.wsl-agent.seed.v1","config":{'
            '"digest":"sha256:44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",'
            '"mediaType":"application/vnd.oci.empty.v1+json","size":2},"layers":['
            '{"annotations":{"org.opencontainers.image.title":"baseline.json"},"digest":"sha256:' + '2' * 64 + '",'
            '"mediaType":"application/vnd.wsl-agent.baseline.v1+json","size":1024},'
            '{"annotations":{"org.opencontainers.image.title":"system.tar.gz"},"digest":"sha256:' + '3' * 64 + '",'
            '"mediaType":"application/vnd.wsl-agent.system.v1.tar+gzip","size":10000},'
            '{"annotations":{"org.opencontainers.image.title":"debian13-agent.tar.gz"},'
            '"digest":"sha256:' + '4' * 64 + '","mediaType":"application/vnd.wsl-agent.core.v1.tar+gzip","size":20000}],'
            '"mediaType":"application/vnd.oci.image.manifest.v1+json","schemaVersion":2}'
        ).encode()
        pin = "sha256:81ae3a246b38c033e564ef90d10405895d61d3bd70d64f3c2f193de2dd4dc55d"
        receipt = S["CoreReceipt"]("local", "5" * 64, "4" * 64, "3" * 64)
        layers = S["decode"](raw, DISTRO, "1" * 40, pin, "2" * 64, receipt=receipt)
        self.assertEqual([layer["size"] for layer in layers], [1024, 10000, 20000])

    def test_receipt_and_private_manifest_tampering(self):
        for publisher, system in (("local", None), ("local", "bad"), ("workflow", self.hashes[1]), ("other", None)):
            with self.assertRaises(ValueError):
                S["CoreReceipt"](publisher, self.local.recipe, self.local.core_sha, system)
        raw = S["encode"](DISTRO, REV, self.hashes, self.sizes, local=True)

        def core_size(value):
            doc = json.loads(raw)
            doc["layers"][2]["size"] = value
            return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()

        for data in (
            self.raw, raw.replace(b'"local"', b'"remote"'),
            raw.replace(b'"local"', b'"local","io.wsl-agent.workflow":"fake"'),
            raw.replace(b"/amd64/core", b"/arm64/core"),
            raw.replace(self.local.recipe.encode(), b"4" * 64),
            raw.replace(REV.encode(), b"b" * 40),
            *(raw.replace(item.encode(), b"3" * 64) for item in self.hashes),
            core_size(True), core_size(0), core_size(S["LIMITS"][2] + 1),
            raw.replace(b'"schemaVersion":2', b'"schemaVersion":1,"schemaVersion":2'),
        ):
            self.assertNotEqual(data, raw)
            with self.assertRaises(ValueError):
                S["decode"](data, DISTRO, REV, "sha256:" + SHA(data), self.hashes[0], receipt=self.local)
        with self.assertRaises(ValueError):
            S["decode"](raw, DISTRO, REV, "sha256:" + SHA(raw), self.hashes[0], receipt=self.receipt)
        changed = core_size(len(self.core) + 1)
        with self.assertRaises(ValueError):
            S["decode"](changed, DISTRO, REV, "sha256:" + SHA(raw), self.hashes[0], receipt=self.local)
        self.registry.manifest.return_value = changed
        self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(self.core)
        with self.assertRaisesRegex(ValueError, "大小"):
            S["fetch"](self.registry, DISTRO, REV, "sha256:" + SHA(changed), self.hashes[0], self.out,
                       receipt=self.local)
        self.assertFalse(self.out.exists())

    def test_no_output_on_corruption_or_failed_lock(self):
        for content in (b"corrupted", b"x" * len(self.core), self.core):
            self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(content)
            verify = Mock(side_effect=ValueError)
            with patch.object(runpy, "run_path", return_value={"verify_image": verify}):
                with self.assertRaises(ValueError):
                    S["fetch"](self.registry, *self.args, self.out, receipt=self.receipt)
            self.assertEqual(verify.called, content == self.core)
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
            self.assertEqual(set(result), {"distro", "recipe", "revision", "digest", "core_sha", "baseline_sha"})
            self.assertEqual(json.loads(self.raw)["annotations"]["io.wsl-agent.workflow"],
                             ".github/workflows/seed.yml@refs/heads/main")
            self.registry.manifest.return_value = b"{}"
            with self.assertRaises(ValueError):
                S["publish"](*args)

    def test_local_package_checks_and_receipt(self):
        bl = self.work / "baseline"
        bl.mkdir()
        (bl / "baseline.json").write_bytes(self.meta)
        (bl / "system.tar.gz").write_bytes(b"offline system")
        seed = self.work / S["core_name"](DISTRO)
        seed.write_bytes(self.core)
        args = (self.registry, DISTRO, REV, bl, SHA(self.meta), seed, SHA(self.core))
        raw = S["encode"](DISTRO, REV, self.hashes, self.sizes, local=True)
        self.assertNotIn("io.wsl-agent.workflow", json.loads(raw)["annotations"])
        self.registry.manifest.return_value = raw
        digest = self.registry.publish.return_value = "sha256:" + SHA(raw)
        with patch.dict(S["BASE"]["verify"].__globals__, inspect_archive=Mock()), patch.object(
                runpy, "run_path", return_value={"verify_image": Mock()}):
            for private, package_id in ((False, 123), (True, 124), (True, 123.0)):
                self.registry.private.return_value = private
                self.registry.package_id = package_id
                with self.assertRaises(ValueError):
                    S["publish"](*args, local_package_id=123)
                self.registry.upload.assert_not_called()
            self.registry.package_id = 123
            self.registry.private.side_effect = [True, False]
            with self.assertRaises(ValueError):
                S["publish"](*args, local_package_id=123)
            self.registry.manifest.assert_called_once_with(digest)
            self.registry.private.side_effect = [True, True]
            result = S["publish"](*args, local_package_id=123)
            self.assertEqual(self.registry.publish.call_args.args[1], raw)
            self.assertEqual(result, dict(distro=DISTRO, revision=REV, digest=digest, recipe=S["recipe"](DISTRO),
                                          publisher="local", package="ghcr.io/shiratori3/wsl-agent-image-seeds",
                                          package_id=123, baseline_sha=self.hashes[0], system_sha=self.hashes[1],
                                          core_sha=self.hashes[2]))

    def test_cli_no_plaintext_fallback_or_network_on_invalid_input(self):
        for token in ("ghp_fake", "gho_fake", "github_pat_fake", "other.0_-", "a" * 4096):
            with patch("getpass.getpass", return_value=token):
                self.assertEqual(CLI["read_token"](False), token)
            with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFIFO)):
                for ending in ("", "\n", "\r\n"):
                    with patch.object(sys, "stdin", Mock(buffer=io.BytesIO((token + ending).encode()))):
                        self.assertEqual(CLI["read_token"](True), token)
        with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFIFO)):
            for bad in (b"", b"\n", b"a\n\n", b"a\r\nb", b"a ", b"a?", b"a" * 4097, b"\xff"):
                with patch.object(sys, "stdin", Mock(buffer=io.BytesIO(bad))), self.assertRaises(ValueError):
                    CLI["read_token"](True)
        with patch.object(sys, "stdin", io.StringIO()), patch.object(os, "fstat", return_value=Mock(st_mode=0o100600)):
            with self.assertRaises(ValueError):
                CLI["read_token"](True)
        cmd = [sys.executable, "-IB", "scripts/pull_seed.py", "--distro", DISTRO, "--revision", REV,
               "--digest", "latest", "--baseline-sha256", SHA(self.meta), "--seed-sha256", SHA(self.core),
               "--publisher", "workflow", "--recipe-sha256", self.receipt.recipe,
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

    def test_temporary_pull_grant(self):
        registry = runpy.run_path(str(ROOT / "lib/seed_registry.py"))["Registry"]
        local = registry(S["PACKAGE"], "shiratori3", "fixture-account", readonly_pat=True)
        local._package_id = 12
        pin = self.args[2]
        with patch.object(local, "private", return_value=True), \
                patch.object(local, "_auth", return_value={"Authorization": "Bearer fixture-pull"}) as exchange:
            with self.assertRaises(ValueError):
                CLI["issue_grant"](local, 13, pin)
            exchange.assert_not_called()
            grant = CLI["issue_grant"](local, 12, pin)
            exchange.assert_called_once_with()
        self.assertNotIn(b"fixture-account", grant)

        def receive(data):
            with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFIFO)), \
                    patch.object(sys, "stdin", Mock(buffer=io.BytesIO(data))):
                return CLI["delegated_reader"](registry, 12, pin)

        reader = receive(grant)
        self.assertEqual(reader.package_id, 12)
        self.assertEqual(reader._auth()["Authorization"], "Bearer fixture-pull")
        with self.assertRaises(ValueError):
            reader._auth(push=True)
        for index, bad in enumerate(("other/pkg", 13, "sha256:" + "f" * 64, 0, "malformed\n")):
            changed = json.loads(grant)
            changed[index] = bad
            with self.assertRaises(ValueError):
                receive(json.dumps(changed).encode())

    def test_colab_cells_and_private_package_id(self):
        doc = (ROOT / "docs/maintainers/SEEDS.md").read_text()
        pull, assemble = re.findall(r"```python\n(.*?)\n```", doc, re.S)
        (self.work / "scripts").mkdir()
        (self.work / "scripts/pull_seed.py").touch()
        for distro, publisher in ((DISTRO, "local"), ("ubuntu-24.04", "local"), (DISTRO, "workflow")):
            self.setup_seed(distro)
            answers = [distro, "123", *self.args[1:], SHA(self.core), publisher, self.local.recipe]
            if publisher == "local":
                answers.append(self.hashes[1])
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
                for private, number in ((False, 123), (True, 123.0), (True, 124)):
                    registry.return_value.private.return_value = private
                    registry.return_value.package_id = number
                    with self.assertRaises(ValueError):
                        CLI["main"]()
                code["OCI"]["fetch"].assert_not_called()
                registry.return_value.package_id = 123
                CLI["main"]()
                registry.assert_called_with(S["PACKAGE"], "shiratori3", "ghp_fixture", readonly_pat=True)
                receipt = code["OCI"]["CoreReceipt"](publisher, self.local.recipe, SHA(self.core),
                                                     self.hashes[1] if publisher == "local" else None)
                code["OCI"]["fetch"].assert_called_once_with(registry.return_value, *self.args, self.work / "seed",
                                                            receipt=receipt)
