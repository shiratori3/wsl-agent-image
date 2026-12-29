"""Full 离线 npm 运行层的来源边界与沙箱调用约束；测试不启动 Node。"""

import base64
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
NPM = runpy.run_path(str(ROOT / "lib/archive_npm.py"))


def package(name, data=b"content", **fields):
    leaf = name.split("/")[-1]
    return {"version": "1.0.0", "resolved": f"https://registry.npmjs.org/{name}/-/{leaf}-1.0.0.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode(), **fields}


class ArchiveNpmTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="archive-npm-test.", dir=tmp)
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.cache = self.work / "cache"
        self.private = self.work / "private"

    def test_locked_production_dependencies(self):
        for name in ("paseo", "dsh"):
            lock = NPM["INPUTS"]["LOCKS"] / name / "package-lock.json"
            selected = NPM["_packages"](json.loads(lock.read_bytes())["packages"])
            self.assertIn("node_modules/node-pty", selected)
            for module in NPM["NATIVE"][name]:
                self.assertTrue(any(("node_modules/" + module).startswith(k + "/") for k in selected), module)
            self.assertNotIn("node_modules/@img/sharp-wasm32", selected)
            self.assertNotIn("node_modules/@emnapi/runtime", selected)
        selected = NPM["_packages"]({
            "node_modules/b": package("b", optional=True, os=["darwin"]),
            "node_modules/b/node_modules/c": package("c"),
            "node_modules/d": package("d", dev=True),
            "node_modules/x": package("x", libc=["glibc"], os=["linux"], cpu=["x64"])})
        self.assertEqual(set(selected), {"node_modules/x"})

    def test_reject_untrusted_locks(self):
        for bad in ({"resolved": "https://registry.npmjs.org/pkg/-/pkg-2.0.0.tgz"},
                    {"resolved": "https://registry.npmjs.org.evil/pkg/-/pkg-1.0.0.tgz"},
                    {"resolved": "file:pkg.tgz"}, {"integrity": "sha1-legacy"},
                    {"link": True}, {"cpu": ["arm64"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                NPM["_packages"]({"node_modules/pkg": {**package("pkg"), **bad}})
        with self.assertRaises(ValueError):
            NPM["_packages"]({"node_modules/../pkg": package("pkg")})

    def test_only_verified_digest_blobs(self):
        digest = hashlib.sha512(b"content").hexdigest()
        relative = NPM["CONTENT"] / digest[:2] / digest[2:4] / digest[4:]
        blob = self.cache / relative
        blob.parent.mkdir(parents=True)
        blob.write_bytes(b"content")
        index = self.cache / "_cacache/index-v5/fake"
        index.parent.mkdir()
        index.write_bytes(b"should not be read")
        selected = {"node_modules/pkg": package("pkg")}
        NPM["_snapshot"](self.cache, self.private, selected)
        self.assertEqual((self.private / relative).read_bytes(), b"content")
        self.assertFalse((self.private / "_cacache/index-v5").exists())
        blob.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "SHA-512"):
            NPM["_snapshot"](self.cache, self.work / "bad", selected)
        blob.unlink()
        blob.symlink_to(self.private / relative)
        with self.assertRaises(OSError):
            NPM["_snapshot"](self.cache, self.work / "link", selected)
        blob.unlink()
        with self.assertRaises(FileNotFoundError):
            NPM["_snapshot"](self.cache, self.work / "missing", selected)

    def test_ci_invokes_only_locked_cli(self):
        sdk = self.work / "sdk"
        directory = self.work / "paseo"
        directory.mkdir()
        (directory / "package-lock.json").write_text('{"packages": {}}')
        run = Mock()
        NPM["_ci"](self.cache, self.work, directory, sdk, run)
        run.assert_called_once()
        cwd, env, node, cli, *args = run.call_args.args
        self.assertEqual(cwd, directory)
        self.assertEqual(node, str(sdk / "bin/node"))
        self.assertEqual(cli, str(sdk / "lib/node_modules/npm/bin/npm-cli.js"))
        self.assertEqual(env["PATH"], str(sdk / "bin"))
        self.assertEqual(env["HOME"], str(self.work))
        self.assertEqual(args, ["ci", "--omit=dev", "--ignore-scripts", "--offline", "--no-audit", "--no-fund",
                                "--no-bin-links"])

    def test_locked_bin_paths(self):
        key = "node_modules/@example/cli"
        program = self.work / key / "bin/main"
        program.parent.mkdir(parents=True)
        program.write_text("fixture")
        cmd = NPM["_bins"]
        for name, leaf in (("../outside", "bin/main"), ("cmd", "../cli/bin/main"), ("cmd", "/bin/sh")):
            with self.assertRaises(ValueError):
                cmd(self.work, key, {"bin": {name: leaf}})
        cmd(self.work, key, {"bin": {"cmd": "bin/main"}})
        self.assertEqual((self.work / "node_modules/.bin/cmd").resolve(strict=True), program)
        self.assertEqual(program.stat().st_mode & 0o777, 0o755)

    def test_plugin_build_is_scoped_and_rechecked(self):
        plugin = NPM["_plugin"]
        app = NPM["APP"]
        sdk = self.work / "sdk"
        (sdk / "bin").mkdir(parents=True)
        (sdk / "bin/node").write_bytes(b"node")
        inputs = NPM["INPUTS"]
        source = self.work / "plugin" / inputs["BETTER_SOURCE"]
        source.mkdir(parents=True)
        (source / "package-lock.json").write_text('{"lockfileVersion":3,"packages":{"":{"dependencies":{}}}}')
        (source / "package.json").write_text('{"dependencies":{}}')
        run = Mock()
        with (patch.dict(NPM["CACHE"], _directory=Mock(return_value=nullcontext()), _copy=Mock()),
              patch.object(app, "unpack"), patch.object(app, "better_paseo_metadata",
                                                         return_value={"build": inputs["BETTER_BUILD"]}),
              patch.object(app, "check_better_paseo") as audit,
              patch.dict(plugin.__globals__, _ci=Mock(), _elf=Mock())):
            directory = plugin(self.cache, self.work, sdk, run)
        staging = self.work / "better-paseo"
        run.assert_called_once()
        cwd, env, *cmd = run.call_args.args
        self.assertEqual(cwd, directory)
        self.assertTrue(cwd.is_relative_to(staging / "plugins/.staging"))
        self.assertEqual(run.call_args.kwargs, {"scope": staging})
        self.assertEqual(env["HOME"], str(staging))
        self.assertEqual(cmd, [str(staging / "node"), "scripts/build-client.mjs", "--install"])
        self.assertEqual((staging / "node").read_bytes(), b"node")
        audit.assert_called_once_with(directory)

    def test_reject_wrong_native_abi(self):
        target = self.work / "pty.node"
        target.write_bytes(b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00\xb7\x00" + bytes(44))
        with self.assertRaisesRegex(ValueError, "x64 ELF"):
            NPM["_elf"](target)
        target.write_bytes(target.read_bytes().replace(b"\xb7\x00", b"\x3e\x00"))
        NPM["_elf"](target)
