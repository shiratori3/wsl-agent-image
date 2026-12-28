"""用独立的临时 Git 仓库检查官方模板历史，绝不访问项目 Git 数据。"""

import hashlib
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
HISTORY = runpy.run_path(str(PROJECT / "lib/official_history.py"))
build = HISTORY["official_build"]
verify = HISTORY["official_verify"]
official_pack = HISTORY["official_pack"]
FIRST, SECOND, LAST = ("1" * 40, "2" * 40, "3" * 40)
JUST = "dot_config/just/justfile"
USER = "dot_config/systemd/user/"
OLD = {JUST: b"old\n", USER + "paseo.service": b"", USER + "magpie-windows-web.service": b"web"}
FULL = {**OLD, USER + "agentapps.slice": b"slice",
        USER + "debian13-agent-opencode.service": bytes(range(256)) * 256}
VERSIONS = ((FIRST, OLD), (SECOND, {**FULL, JUST: b"x" * 65535}), (LAST, FULL))


class OfficialHistory(unittest.TestCase):
    def test_modular_extension_preserves_prior_history(self):
        extra = {path: b"module\n" for path in HISTORY["_OFFICIAL_ZSH"]}
        current = ("4" * 40, {**FULL, **extra})
        extended = VERSIONS + (current,)
        self.assertEqual(len(extra), 13)
        self.assertEqual(verify(build(VERSIONS, FIRST), extended), (LAST, FIRST))
        self.assertEqual(verify(build(extended, LAST), extended), (current[0], LAST))
        for path in ("dot_config/zsh/99.local.sh", "dot_p10k.zsh"):
            self.assertRaises(ValueError, build, VERSIONS + ((current[0], {**current[1], path: b"x"}),))
        self.assertRaises(ValueError, build, extended + (("5" * 40, FULL),))

    def test_prefixes_and_reproducibility(self):
        for n in range(1, 4):
            versions = VERSIONS[:n]
            reordered = tuple((v, dict(reversed(list(t.items())))) for v, t in versions)
            for previous in [None] + [v for v, _ in versions[:-1]]:
                data = build(versions, previous)
                self.assertEqual(build(reordered, previous), data)
                self.assertEqual(verify(data, VERSIONS), (versions[-1][0], previous))
        self.assertRaises(ValueError, verify, build(VERSIONS), VERSIONS[:-1])

    def test_invalid_input(self):
        for version in ("", "0" * 40, "a" * 39, "G" * 40, "a" * 40 + "\n", None):
            self.assertRaises(ValueError, build, ((version, OLD),))
        for versions in ((), ((FIRST, OLD), (FIRST, FULL)), ((FIRST, FULL),),
                         ((FIRST, OLD), (SECOND, OLD)), ((FIRST, {}),),
                         ((FIRST, {**OLD, JUST: "text"}),)):
            self.assertRaises(ValueError, build, versions)
            self.assertRaises(ValueError, verify, build(VERSIONS[:1]), versions)
        for path in ("../justfile", "/etc/passwd", ".git/config", USER + "other.service"):
            self.assertRaises(ValueError, build, ((FIRST, {**OLD, path: b"x"}),))
        for previous in (LAST, "", "4" * 40):
            self.assertRaises(ValueError, build, VERSIONS, previous)

    def test_untrusted_bundle(self):
        data = build(VERSIONS, FIRST)
        header, pack = data.split(b"\n\n", 1)
        lines = header.splitlines()
        altered = pack[:-20].replace(b"slice", b"Slice", 1)
        self.assertNotEqual(altered, pack[:-20])
        for invalid in (None, b"", data[:-1], data + b"\0", data.replace(b"latest", b"current"),
                        data.replace(b"latest", b"stable"),
                        data.replace(lines[2][:40], lines[1][:40], 1),
                        data.replace(lines[1][:40], lines[2][:40], 1),
                        data.replace(lines[-1], lines[-2]), data.replace(lines[-1], b""),
                        data.replace(b"\n\n", b"\n" + lines[1] + b"\n\n", 1),
                        header + b"\n\n" + altered + hashlib.sha1(altered).digest(),
                        build(((FIRST, {**OLD, JUST: b"foreign"}),) + VERSIONS[1:])):
            self.assertRaises(ValueError, verify, invalid, VERSIONS)

    @unittest.skipUnless(shutil.which("git"), "需要本机 Git")
    def test_standard_git(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="official-history-", dir=tmp) as folder:
            root = Path(folder)
            env = {"HOME": folder, "XDG_CONFIG_HOME": folder, "TMPDIR": folder,
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                   "GIT_CEILING_DIRECTORIES": folder, "GIT_ALLOW_PROTOCOL": "file",
                   "GIT_ATTR_NOSYSTEM": "1", "LC_ALL": "C", "PATH": "/usr/bin:/bin"}
            binary = shutil.which("git")

            def git(*args, cwd=root):
                result = subprocess.run([binary, "-c", "core.hooksPath=/dev/null", *args],
                                        cwd=cwd, env=env, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            for versions, previous in ((VERSIONS[:1], None), (VERSIONS, SECOND)):
                current = versions[-1][0]
                bundle = root / (current + ".bundle")
                bundle.write_bytes(build(versions, previous))
                repo = root / current
                git("init", "--bare", "--template=", "-b", "latest", repo)
                git("bundle", "verify", bundle, cwd=repo)
                git("bundle", "unbundle", bundle, cwd=repo)
                refs = {name: oid for oid, name in
                        (line.split() for line in git("ls-remote", bundle, cwd=repo).decode().splitlines())}
                expected = {"refs/tags/" + v for v, _ in versions} | {"refs/heads/latest"}
                if previous:
                    expected.add("refs/heads/previous")
                    self.assertEqual(refs["refs/heads/previous"], refs["refs/tags/" + previous])
                self.assertEqual(set(refs), expected)
                self.assertEqual(refs["refs/heads/latest"], refs["refs/tags/" + current])
                oid, name, pack, index = official_pack(versions)
                self.assertEqual(oid, refs["refs/heads/latest"])
                self.assertEqual(name, "pack-" + hashlib.sha1(pack[:-20]).hexdigest())
                self.assertEqual(pack, bundle.read_bytes().split(b"\n\n", 1)[1])
                packed = root / (current + "-packed")
                git("init", "--bare", "--template=", "-b", "latest", packed)
                base = packed / "objects/pack" / name
                base.with_suffix(".pack").write_bytes(pack)
                base.with_suffix(".idx").write_bytes(index)
                git("verify-pack", "-v", base.with_suffix(".idx"), cwd=packed)
                git("fsck", "--full", "--strict", oid, cwd=packed)
                self.assertEqual(git("rev-list", "--count", oid, cwd=packed).strip(),
                                 str(len(versions)).encode())
                clone = root / (current + "-clone")
                git("clone", "--template=", "-b", "latest", bundle, clone)
                git("fsck", "--full", "--strict", cwd=clone)
                self.assertEqual(git("rev-list", "--reverse", "HEAD", cwd=clone).decode().splitlines(),
                                 [refs["refs/tags/" + v] for v, _ in versions])
                for version, files in versions:
                    oid = refs["refs/tags/" + version]
                    names = git("ls-tree", "-r", "--name-only", oid, cwd=clone)
                    self.assertEqual(names.decode().splitlines(), sorted(files))
                    for path, data in files.items():
                        self.assertEqual(git("cat-file", "blob", oid + ":" + path, cwd=clone), data)
