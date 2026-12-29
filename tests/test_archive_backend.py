"""归档入口、独立信任、范围和发布前失败。只写隔离的合成输入。"""

import hashlib
from contextlib import chdir
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]
BACKEND = runpy.run_path(str(PROJECT / "lib/archive_backend.py"))


def load(distro, profile):
    return runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": distro, "PROFILE": profile})


def fixture(image):
    names = {n for n in image["LEAN_FILES"] if n.startswith("home/agent/")}
    names.update(image["TEAM_FILES"], image["CHEZ_FILES"], image["OPTIONAL_FILES"])
    names.add(image["NODE_HOME"] + "bin/node")
    return {n: (b"fixture", 0o644, 1000 if n.startswith("home/agent/") else 0, None) for n in names}


class ArchiveBackendTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="archive-cli.")))
        self.seed = self.work / "debian13-agent.tar.gz"
        self.seed.write_bytes(b"fixture")
        self.sha = hashlib.sha256(self.seed.read_bytes()).hexdigest()
        self.cache = self.work / "cache"
        self.cache.mkdir()
        self.out = self.work / "output"

    def test_seed_digest_and_independent_snapshot(self):
        snapshot = BACKEND["snapshot"]
        copy = self.work / "private"
        snapshot(self.seed, self.sha, copy)
        self.seed.write_bytes(b"changed")
        self.assertEqual(copy.read_bytes(), b"fixture")
        with self.assertRaisesRegex(ValueError, "摘要"):
            snapshot(self.seed, self.sha, self.work / "bad")
        for link in (os.link, os.symlink):
            other = self.work / "alias"
            link(copy, other)
            with self.assertRaises(ValueError):
                snapshot(other, self.sha, self.work / "another")
            other.unlink()

    def test_termination_cleans_work_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(InterruptedError), BACKEND["workspace"](self.work) as private:
            (private / "snapshot").write_bytes(b"fixture")
            signal.raise_signal(signal.SIGTERM)
        self.assertFalse(private.exists())
        self.assertIs(signal.getsignal(signal.SIGTERM), previous)

    @unittest.skipIf(os.getuid() == 0, "普通账号入口")
    def test_cli_protects_original_delivery_from_relative_seed(self):
        files = self.work / "product/files"
        files.mkdir(parents=True, mode=0o700)
        files.parent.chmod(0o700)
        seed = self.seed.rename(files / self.seed.name)
        with chdir(files):
            result = subprocess.run(
                [sys.executable, "-IB", PROJECT / "image.py", "archive", "--distro", "debian-13",
                 "--profile", "core", "--seed", seed.name, "--seed-sha256", self.sha,
                 "--cache", self.cache, "--output", files.parent / "bad"],
                capture_output=True, text=True, timeout=15,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("原交付目录", result.stderr)
        self.assertEqual(list(files.parent.iterdir()), [files])

    def test_locked_accounts(self):
        check = load("debian-13", "core")["check_locked_accounts"]
        groups = {"root": 0, "agent": 1000, "shadow": 42, "sudo": 27, "docker": 999}
        texts = {
            "etc/passwd": "root:x:0:0::/root:/bin/bash\nagent:x:1000:1000::/home/agent:/bin/zsh\n",
            "etc/shadow": "root:!:0::::::\nagent:!:0::::::\n",
            "etc/group": "".join(f"{name}:x:{gid}:\n" for name, gid in groups.items()),
            "etc/gshadow": "".join(f"{name}:!::\n" for name in groups),
        }
        members = {name: SimpleNamespace(isfile=lambda: True, uid=0, gid=42 if name.endswith("shadow") else 0,
                                         mode=0o640 if name.endswith("shadow") else 0o644) for name in texts}
        check(texts, members)
        for name, data in texts.items():
            with self.assertRaises(ValueError):
                check({**texts, name: data + data}, members)
            with patch.object(members[name], "mode", 0o666), self.assertRaises(ValueError):
                check(texts, members)
        for name, old, new in (("passwd", "0:0", "1:0"), ("passwd", "0:0", "0:7"),
                               ("shadow", "root:!", "root:!hash"), ("gshadow", "docker:!::", "docker:!::agent"),
                               ("group", "sudo:x:27", "sudo:x:0")):
            key = "etc/" + name
            with self.assertRaises(ValueError):
                check({**texts, key: texts[key].replace(old, new)}, members)

    def test_only_core_or_agent_scopes(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            for profile in ("core", "agent"):
                image = load(distro, profile)
                items = fixture(image)
                with self.assertRaisesRegex(ValueError, "超出"):
                    BACKEND["overlay"](image, {**items, "etc/passwd": (b"x", 0o644, 0, None)})
                mise = "home/agent/.local/bin/mise"
                with self.assertRaisesRegex(ValueError, "属主"):
                    BACKEND["overlay"](image, {**items, mise: (b"x", 0o755, 0, None)})
                missing = items.copy()
                del missing[mise]
                with self.assertRaisesRegex(ValueError, "mise"):
                    BACKEND["overlay"](image, missing)
                remove = BACKEND["overlay"](image, items)
                self.assertIn(image["NODE_HOME"].rstrip("/"), remove)
                self.assertIn(mise, remove)
                self.assertFalse({"etc/shadow", "etc/wsl.conf", "home/agent"} & remove)
                self.assertEqual(items[image["MARKER"]][0], image["MARKER_TEXT"].encode())
                self.assertIn(image["MARKER_TEXT"].strip().encode(), items[image["WINDOWS_BIND"]][0])

    def test_cli_rejects_wrong_inputs_without_publication(self):
        for profile, sha, seed in (("core", "0" * 64, self.seed), ("agent", self.sha, self.seed),
                                   ("full", self.sha, self.seed), ("core", self.sha, self.work / "system.tar.gz")):
            cmd = [sys.executable, "-IB", PROJECT / "image.py", "archive", "--distro", "debian-13",
                   "--profile", profile, "--seed", seed, "--seed-sha256", sha,
                   "--cache", self.cache, "--output", self.out]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(self.out.exists())
            self.assertFalse(list(self.work.glob(".archive-*")))

    def test_failed_final_check_never_publishes(self):
        image = load("debian-13", "core")
        verify_seed = Mock()
        verify = Mock(side_effect=ValueError("验收失败"))
        publish = Mock()
        image.update(verify_image=verify_seed, verify=verify, write_delivery=Mock(), publish=publish)
        args = SimpleNamespace(distro="debian-13", profile="core", seed=self.seed,
                               seed_sha256=self.sha, cache=self.cache, output=self.out)
        modules = [{"prepare": Mock(return_value=fixture(image))}, {"rewrite": Mock(return_value={})}]
        with (patch.dict(BACKEND["assemble"].__globals__, check_invocation=lambda *_: (self.cache, self.out)),
              patch.object(runpy, "run_path", side_effect=modules),
              self.assertRaisesRegex(ValueError, "验收失败")):
            BACKEND["assemble"](args, image)
        self.assertTrue(verify_seed.call_args.kwargs["locked"])
        self.assertTrue(verify.call_args.kwargs["locked"])
        publish.assert_not_called()
        self.assertFalse(list(self.work.glob(".archive-*")))
