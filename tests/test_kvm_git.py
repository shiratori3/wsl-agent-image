"""合成签名、对象清单和进程替身；不联网、不读缓存、不运行 Git。"""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("kvm_git", ROOT / "lib/kvm_git.py")
G = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(G)
UPSTREAM = G.AUDIT["UPSTREAM"]
SIGNATURE = b"-----BEGIN PGP SIGNATURE-----\n\nfixture\n-----END PGP SIGNATURE-----\n"
PACK = b"PACK\0\0\0\2\0\0\0\2fixture"


def bundle(commit):
    return f"# v2 git bundle\n{commit} refs/heads/image-pin\n\n".encode() + PACK


class GitTests(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.shallow = b"false\n"
        self.tag = G.TAG
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / ".tmp")))
        self.work, self.dest = self.root / "work", self.root / "dest"
        self.work.mkdir(mode=0o700)
        self.pins = {key: hashlib.sha256(bundle(spec["commit"])).hexdigest() for key, spec in UPSTREAM.items()}
        self.exports = {account: account.encode() for account in G.KEY_PINS}
        self.enterContext(patch.dict(G.KEY_PINS, {account: (len(data), hashlib.sha256(data).hexdigest())
                                                   for account, data in self.exports.items()}))
        self.capabilities = "scSC"
        self.extra_pub = b""
        self.wrong_fpr = False
        self.shown = []
        self.process = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.inspect = Mock()
        self.enterContext(patch.dict(G.AUDIT, _inspect=self.inspect))
        self.enterContext(patch.dict(G.MATERIALS, _run=self.gpg))
        self.enterContext(patch.dict(G.MATERIALS["_signature"].__globals__, _run=self.gpg))
        self.enterContext(patch.object(G, "_object", side_effect=self.obj))
        self.git = self.enterContext(patch.object(G, "_git", side_effect=self.reply))
        self.requests = []
        self.fetch_refs = []
        self.payloads = []
        self.extra = b""
        self.status = b""

    def fetch(self, url, path, limit):
        self.requests.append(url)
        self.role = list(UPSTREAM)[len(self.requests) - 1]
        account, _ = G.SIGNERS[self.role]
        self.assertEqual(url, f"https://github.com/{account}.gpg")
        self.assertLessEqual(limit, 2 << 20)
        path.write_bytes(b"armored public keys")

    def gpg(self, work, program, *args):
        account, key = G.SIGNERS[self.role]
        if program == "/usr/bin/gpg":
            self.assertIn("--no-auto-key-retrieve", args)
            if "--show-keys" in args:
                self.assertEqual(args[-3:], ("--with-colons", "--show-keys", work / "signer.gpg"))
                self.shown.append(account)
                fingerprint = "0" * 40 if self.wrong_fpr else key
                return (f"pub:-:2048:1:fixture:::::::{self.capabilities}:\nfpr:::::::::{fingerprint}:\n".encode()
                        + self.extra_pub)
            if "--export" in args:
                self.assertIn("--no-default-keyring", args)
                self.assertEqual(args[args.index("--keyring") + 1], work / "all.gpg")
                self.assertEqual(args[-2:], ("--export", key))
                args[args.index("--output") + 1].write_bytes(self.exports[account])
            else:
                self.assertEqual(args[-4:], ("--output", work / "all.gpg", "--dearmor", work / "all.asc"))
                (work / "all.gpg").write_bytes(b"multiple keys")
            return b""
        self.assertEqual(program, "/usr/bin/gpgv")
        self.assertEqual(args[args.index("--keyring") + 1], work / "signer.gpg")
        self.assertEqual((work / "signer.gpg").read_bytes(), self.exports[account])
        self.assertEqual(args[-2].read_bytes(), SIGNATURE)
        self.payloads.append(args[-1].read_bytes())
        return self.status + f"[GNUPG:] VALIDSIG {key} 2026-01-01 1 0 4 0 1 8 00 {key}\n".encode()

    def obj(self, repo, kind, oid):
        spec = UPSTREAM[self.role]
        if kind == "tag":
            self.assertEqual(oid, G.TAG)
            return (f"object {spec['commit']}\ntype commit\ntag v1.20.0\ntagger Test\n\nmessage\n".encode()
                    + SIGNATURE)
        self.assertEqual(oid, spec["commit"])
        head = f"tree {spec['tree']}\ncommitter Test".encode()
        if self.role == "zinit":
            head += b"\ngpgsig " + SIGNATURE.replace(b"\n", b"\n ")
        return head + b"\n\nmessage\n"

    def reply(self, repo, *args, data=b"", out=None):
        if args[0] == "init":
            self.assertIn("--bare", args)
            return b""
        if args[0] == "fetch":
            self.fetch_refs.append(args[-2:])
            self.assertIn("--no-tags", args)
            self.assertIn("--no-recurse-submodules", args)
            return b""
        if args == ("rev-parse", "--is-shallow-repository"):
            return self.shallow
        if args[0] == "rev-parse":
            self.assertEqual(args, ("rev-parse", "--verify", "refs/probe/target"))
            return (self.tag + "\n").encode()
        commit = UPSTREAM[self.role]["commit"].encode()
        ids = [commit, b"0" * 40]
        if args[0] == "cat-file":
            if self.role == "p10k" and repo.name == "upstream.git":
                ids.append(G.TAG.encode())
            return b"\n".join(ids) + b"\n" + self.extra
        if args[0] == "rev-list":
            self.assertEqual(args[-1].encode(), commit)
            return b"\n".join(ids) + b"\n"
        self.assertEqual(args, ("pack-objects", "--stdout", "--no-reuse-object", "--no-reuse-delta",
                                "--threads=1", "--compression=6", "--window=10", "--depth=50"))
        self.assertEqual(data, b"\n".join(sorted(ids)) + b"\n")
        out.write(PACK)

    def reject(self):
        with self.assertRaisesRegex(ValueError, "^Core Git verification failed$"):
            G.prepare(self.work, self.fetch, self.dest, self.pins)
        self.assertFalse(os.path.lexists(self.dest))
        self.assertEqual(list(self.work.iterdir()), [])

    def test_two_sources(self):
        pins = G.prepare(self.work, self.fetch, self.dest, self.pins)
        self.assertEqual(self.shown, ["web-flow", "romkatv"])
        expected = runpy.run_path(str(ROOT / "lib/native_inputs.py"))["bundles"]()
        self.assertEqual(pins.keys(), expected.keys())
        self.assertEqual(self.fetch_refs, [
            ("https://github.com/zdharma-continuum/zinit.git", UPSTREAM["zinit"]["commit"]),
            ("https://github.com/romkatv/powerlevel10k.git", "refs/tags/v1.20.0:refs/probe/target")])
        self.assertEqual(self.log.getvalue().splitlines(), [
            f"KVM_GIT {role} {step}" for role in ("zinit", "p10k")
            for step in ("key", "fetch", "signature", "objects", "pack", "digest", "strict")])
        self.assertEqual(self.payloads, [
            f"tree {UPSTREAM['zinit']['tree']}\ncommitter Test\n\nmessage\n".encode(),
            f"object {UPSTREAM['p10k']['commit']}\ntype commit\ntag v1.20.0\ntagger Test\n\nmessage\n".encode()])
        self.assertEqual(self.inspect.call_count, 2)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {Path(k).name for k in expected})
        for name, rev in expected.items():
            path = self.dest / Path(name).name
            self.assertEqual(path.read_bytes(), bundle(rev))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(pins[name], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertFalse(list(self.work.iterdir()))
        with self.assertRaises(ValueError):
            G.prepare(self.work, self.fetch, self.dest, self.pins)
        self.assertEqual(len(self.requests), 2)

    def test_bad_pins_before_network(self):
        valid = self.pins
        for pins in ({}, valid | {"third": "a" * 64}, valid | {"zinit": "A" * 64}):
            self.pins = pins
            self.reject()
        self.pins = valid
        with patch("os.geteuid", return_value=0):
            self.reject()
        self.work.chmod(0o755)
        self.reject()
        self.assertFalse(self.requests)

    def test_second_digest_mismatch(self):
        self.pins["p10k"] = "0" * 64
        self.reject()
        self.assertEqual(self.inspect.call_count, 1)
        self.assertEqual(list(self.root.iterdir()), [self.work])
        self.assertEqual(self.log.getvalue().splitlines()[-1], "KVM_GIT p10k digest")

    def test_shallow_repository(self):
        self.shallow = b"true\n"
        self.reject()
        self.assertFalse(self.payloads)
        self.assertEqual(self.log.getvalue().splitlines(), ["KVM_GIT zinit key", "KVM_GIT zinit fetch"])

    def test_wrong_local_tag(self):
        self.tag = "0" * 40
        self.reject()
        self.assertEqual(self.log.getvalue().splitlines()[-1], "KVM_GIT p10k signature")
        self.assertEqual(self.inspect.call_count, 1)

    def test_expired_signature(self):
        self.status = b"[GNUPG:] EXPKEYSIG 123 secret\n"
        self.reject()
        self.assertEqual(self.log.getvalue().splitlines(), [
            "KVM_GIT zinit key", "KVM_GIT zinit fetch", "KVM_GIT zinit signature"])
        self.inspect.assert_not_called()

    def test_wrong_public_key(self):
        self.wrong_fpr = True
        self.reject()
        self.assertEqual(self.shown, ["web-flow"])
        self.git.assert_not_called()

    def test_extra_primary(self):
        self.extra_pub = b"pub:-:2048:1:extra:::::::scSC:\nfpr:::::::::" + b"A" * 40 + b":\n"
        self.reject()
        self.assertEqual(self.shown, ["web-flow"])
        self.git.assert_not_called()

    def test_subkey_signing_only(self):
        self.capabilities = "cSC"
        self.reject()
        self.assertEqual(self.shown, ["web-flow"])
        self.git.assert_not_called()

    def test_changed_export_before_show(self):
        self.exports["web-flow"] = b"x" * len(self.exports["web-flow"])
        self.reject()
        self.assertFalse(self.shown)
        self.git.assert_not_called()

    def test_wrong_signature_fingerprint(self):
        with patch.dict(G.MATERIALS["_signature"].__globals__,
                        _run=lambda *args: b"[GNUPG:] VALIDSIG wrong date 1 0 4 0 1 8 00 wrong\n"):
            self.reject()
        self.inspect.assert_not_called()

    def test_extra_object(self):
        self.extra = b"a" * 40 + b"\n"
        self.reject()
        self.inspect.assert_not_called()

    def test_inspection_required(self):
        self.inspect.side_effect = ValueError("secret")
        self.reject()

    def test_tag_target(self):
        spec = UPSTREAM["p10k"]
        with patch.object(G, "_object", side_effect=[f"tree {spec['tree']}\n".encode(),
                                                     b"object wrong\ntype commit\ntag v1.20.0\n" + SIGNATURE]):
            with self.assertRaises(ValueError):
                G._signed(self.work, "p10k", spec)


class CommandTests(unittest.TestCase):
    def test_git_env(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp, \
                patch.dict(os.environ, GIT_DIR="bad", GITHUB_TOKEN="secret", HTTPS_PROXY="bad"), \
                patch("subprocess.Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.returncode = 0
            for command, protocol in (("fetch", "https"), ("pack-objects", "")):
                G._git(Path(temp) / "repo", command)
                args, kwargs = popen.call_args
                env = kwargs["env"]
                self.assertEqual(env["GIT_ALLOW_PROTOCOL"], protocol)
                self.assertFalse({"GIT_DIR", "GITHUB_TOKEN", "HTTPS_PROXY"} & env.keys())
                self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
                self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(args[0][0], "/usr/bin/prlimit")
                self.assertTrue({"core.hooksPath=/dev/null", "http.followRedirects=false", "credential.helper=",
                                 "core.bigFileThreshold=16m", "--no-replace-objects"} <= set(args[0]))
                self.assertTrue(kwargs["start_new_session"])
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                child.communicate.assert_called_with(b"", timeout=120)

    def test_wrong_object(self):
        with patch.object(G, "_git", return_value=b"untrusted"), self.assertRaises(ValueError):
            G._object(None, "commit", "0" * 40)
