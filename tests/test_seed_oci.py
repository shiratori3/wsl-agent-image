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
                    S["decode"](bad, distro, REV, "sha256:" + SHA(bad), SHA(self.meta), SHA(self.core))
            self.registry.download.side_effect = lambda digest, size, path: path.write_bytes(self.core)
            with patch.object(runpy, "run_path", return_value={"verify_image": Mock()}):
                S["fetch"](self.registry, *args, self.work / distro, core_sha=SHA(self.core))
            self.registry.download.assert_called_once()
            self.assertEqual((self.work / distro / S["core_name"](distro)).read_bytes(), self.core)
            self.registry.reset_mock()

    def test_pre_winc_only_reviewed_local_core(self):
        revision = "af74d0bf0eecdf30222e6a6e0a60042f62bfcbae"
        current = S["BASE"]["manifest"]
        script = SHA((ROOT / "build.sh").read_bytes()).encode()
        targets = SHA((ROOT / "lib/targets.py").read_bytes()).encode()

        def before(distro, system):
            data = current(distro, system).replace(
                script, b"97504ecce7cacc6e856cf402ff8432b7bf9e0a6d9621eec21e30188ec70e0034")
            return data.replace(targets, b"504f29490eac8874631228807d3e6ca95d5a6df6c855b5a16fa1d41eb44e7f4b")

        for distro in (DISTRO, "ubuntu-24.04"):
            with patch.dict(S["BASE"], manifest=before):
                self.setup_seed(distro)
                raw = S["encode"](distro, revision, self.hashes, self.sizes, local=True)
                workflow = S["encode"](distro, revision, self.hashes, self.sizes)
                other = S["encode"](distro, REV, self.hashes, self.sizes, local=True)

            def decode(data, rev=revision, baseline=self.hashes[0], core=self.hashes[2]):
                return S["decode"](data, distro, rev, "sha256:" + SHA(data), baseline, core)

            self.assertEqual(decode(raw), json.loads(raw)["layers"])
            with self.assertRaises(ValueError):
                S["encode"](distro, revision, self.hashes, self.sizes, local=True)
            old_recipe = S["LOCAL_RECIPES"][distro].encode()
            other_distro = "ubuntu-24.04" if distro == DISTRO else DISTRO
            for data, kwargs in (
                (workflow, {}), (other, {"rev": REV}), (raw, {"core": None}),
                (raw, {"core": "1" * 64}), (raw, {"baseline": "2" * 64}),
                (raw.replace(b'"local"', b'"remote"'), {}),
                (raw.replace(b'"local"', b'"local","io.wsl-agent.workflow":"fake"'), {}),
                (raw.replace(self.hashes[1].encode(), b"3" * 64), {}),
                (raw.replace(b"/amd64/core", b"/arm64/core"), {}),
                (raw.replace(old_recipe, S["LOCAL_RECIPES"][other_distro].encode()), {}),
                (raw.replace(old_recipe, S["recipe"](distro).encode()), {}),
            ):
                with self.subTest(distro=distro, kwargs=kwargs), self.assertRaises(ValueError):
                    self.assertNotEqual((data, kwargs), (raw, {}))
                    decode(data, **kwargs)
            with patch.dict(S["BASE"], manifest=lambda d, h: current(d, h) + b"\n"):
                with self.assertRaisesRegex(ValueError, "系统配方"):
                    decode(raw)
            with patch.dict(S["BASE"], manifest=lambda d, h: current(d, h).replace(targets, b"4" * 64)):
                with self.assertRaisesRegex(ValueError, "lib/targets.py"):
                    decode(raw)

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
