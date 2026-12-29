"""用合成字节验证离线审计边界；真实 Git 仅处理内存构造的微型包。"""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mkosi_git", ROOT / "lib/mkosi_git.py")
G = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(G)


class GitEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / ".tmp")))
        self.enterContext(patch.dict(G.PLAN, ordinary_user=lambda: None))
        self.run = self.enterContext(patch("subprocess.run", side_effect=AssertionError))
        self.git = self.enterContext(patch.object(G, "_git", side_effect=self.reply))
        self.paths = {}
        for key, item in G.UPSTREAM.items():
            commit = item["commit"]
            path = self.source / (commit + ".bundle")
            path.write_bytes(f"# v2 git bundle\n{commit} refs/heads/image-pin\n\n".encode()
                             + b"PACK\0\0\0\2\0\0\0\1" + bytes(20))
            path.chmod(0o600)
            self.paths[key] = path

    def reply(self, repo, command, *args):
        if command == "init":
            (repo / "objects/pack").mkdir(parents=True)
            return b""
        if command == "index-pack":
            self.assertEqual(args[0], "--strict")
            self.assertTrue(Path(args[1]).read_bytes().startswith(b"PACK"))
            return b"0" * 40 + b"\n"
        if command == "cat-file":
            return b"commit\n"
        if command == "fsck":
            self.assertIn("--unreachable", args)
            return b""
        spec = next(item for item in G.UPSTREAM.values() if any(item["commit"] in arg for arg in args))
        if command == "rev-parse":
            return (spec["tree"] + "\n").encode()
        self.assertEqual(command, "ls-tree")
        path = args[-1]
        return f"100644 blob {spec['entries'][path]}\t{path}\0".encode()

    def test_pending_only(self):
        result = G.audit(self.source)
        self.assertIs(result["approved"], False)
        for role, path in self.paths.items():
            record = result["bundles"][role]
            self.assertEqual(record["candidate_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(record["bytes"], path.stat().st_size)
            self.assertEqual(record["tree"], G.UPSTREAM[role]["tree"])
        self.assertEqual(set(self.source.iterdir()), set(self.paths.values()))

    def test_reject_before_git(self):
        with patch.dict(G.PLAN, CACHE=self.source), self.assertRaises(ValueError):
            G.audit(self.source)
        with patch.object(G, "LIMIT", 8), self.assertRaises(ValueError):
            G.audit(self.source)
        sums = self.source / "SHA256SUMS"
        sums.write_bytes(b"not trusted")
        with self.assertRaises(ValueError):
            G.audit(self.source)
        sums.unlink()
        path = self.paths["zinit"]
        original = path.read_bytes()
        for data in (original.replace(b"image-pin", b"other-pin"), original.replace(b"v2", b"v3"),
                     original.replace(b"PACK", b"JUNK"), original.replace(b"\0\0\0\1", b"\xff" * 4)):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                G.audit(self.source)
        path.unlink()
        path.symlink_to(self.paths["p10k"])
        with self.assertRaises(ValueError):
            G.audit(self.source)
        self.git.assert_not_called()

    def test_mismatches(self):
        for step in ("index-pack", "cat-file", "fsck", "rev-parse", "ls-tree"):
            def mismatch(repo, command, *args):
                return b"unexpected\n" if command == step else self.reply(repo, command, *args)
            self.git.side_effect = mismatch
            with self.subTest(step=step), self.assertRaises(ValueError):
                G.audit(self.source)
        self.git.side_effect = subprocess.TimeoutExpired("git", 90)
        with self.assertRaises(subprocess.TimeoutExpired):
            G.audit(self.source)

    def test_git_isolation(self):
        self.run.side_effect = None
        with patch.dict(os.environ, GIT_DIR="bad", GIT_CONFIG_COUNT="42", HTTPS_PROXY="unused"):
            GitEvidenceTests.original_git(self.source, "init", "--bare", "--template=")
        args, kwargs = self.run.call_args
        self.assertEqual(args[0][0], "/usr/bin/prlimit")
        self.assertIn("core.hooksPath=/dev/null", args[0])
        self.assertIn("/usr/bin/git", args[0])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], 90)
        env = kwargs["env"]
        self.assertFalse({"GIT_DIR", "GIT_CONFIG_COUNT", "HTTPS_PROXY"} & env.keys())
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")

    original_git = staticmethod(G._git)


@unittest.skipUnless(os.getuid() and os.getgid() and Path("/usr/bin/git").is_file()
                     and Path("/usr/bin/prlimit").is_file(), "需普通用户及受限 Git")
class SyntheticPackTests(unittest.TestCase):
    def test_offline_commands(self):
        # 手工编码三个无增量对象，不运行 git commit，不在任何仓库创建引用。
        pack = bytearray(b"PACK\0\0\0\2\0\0\0\3")

        def add(kind, data):
            number = {"blob": 3, "tree": 2, "commit": 1}[kind]
            size = len(data)
            first = number << 4 | (size & 15)
            size >>= 4
            while size:
                pack.append(first | 128)
                first, size = size & 127, size >> 7
            pack.append(first)
            pack.extend(zlib.compress(data))
            return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).hexdigest()

        blob = add("blob", b"offline fixture\n")
        tree = add("tree", b"100644 fixture\0" + bytes.fromhex(blob))
        actor = "Fixture <test@example.invalid> 1600000000 +0000"
        commit = add("commit", f"tree {tree}\nauthor {actor}\ncommitter {actor}\n\nfixture\n".encode())
        pack.extend(hashlib.sha1(pack).digest())
        header = f"# v2 git bundle\n{commit} refs/heads/image-pin\n\n".encode()
        spec = {"commit": commit, "tree": tree, "entries": {"fixture": blob}}
        with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp:
            G._inspect(Path(temp) / "repo", io.BytesIO(header + pack), spec)
