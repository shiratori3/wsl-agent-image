"""个人上传入口只用合成令牌和替身，不访问网络。"""

import getpass
import io
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/push_seed.py"
CLI = runpy.run_path(str(SCRIPT))
REV = "a" * 40
TOKEN = "ghp_fixture"


class PushTests(unittest.TestCase):
    def setUp(self):
        self.argv = [str(SCRIPT), "--distro", "debian-13", "--revision", REV, "--package-id", "123",
                     "--baseline", "baseline", "--baseline-sha256", "b" * 64,
                     "--core", "debian13-agent.tar.gz", "--seed-sha256", "c" * 64]

    def test_pipe_only_no_getpass_fallback(self):
        with patch.object(getpass, "getpass", side_effect=getpass.GetPassWarning), \
                self.assertRaises(getpass.GetPassWarning):
            CLI["read_token"](False)
        with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFREG)), self.assertRaises(ValueError):
            CLI["read_token"](True)
        with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFIFO)):
            for token in (TOKEN + "\n\n", "gho_a\ngho_b", "a" * 4097, "", "\n", "ghp_?", "a ", "a\r", "中"):
                with patch.object(sys, "stdin", Mock(buffer=io.BytesIO(token.encode()))), self.assertRaises(ValueError):
                    CLI["read_token"](True)
            for token in (TOKEN, "gho_fake", "github_pat_fake", "other.0_-", "a" * 4096):
                for ending in ("", "\n", "\r\n"):
                    with patch.object(sys, "stdin", Mock(buffer=io.BytesIO((token + ending).encode()))):
                        self.assertEqual(CLI["read_token"](True), token)
                with patch.object(getpass, "getpass", return_value=token):
                    self.assertEqual(CLI["read_token"](False), token)

    def test_check_head_before_token_and_fixed_destination(self):
        factory = Mock()
        publish = Mock(return_value={"publisher": "local", "package_id": 123})
        with patch.object(sys, "argv", self.argv), patch.object(os, "umask"), \
                patch.object(sys, "flags", Mock(isolated=True, dont_write_bytecode=True)), \
                patch.object(subprocess, "run") as git, patch.object(getpass, "getpass", return_value=TOKEN) as prompt, \
                patch.dict(CLI["main"].__globals__, Registry=factory), patch.dict(CLI["OCI"], publish=publish), \
                patch.object(sys, "stdout", io.StringIO()) as output:
            git.return_value.stdout = b"d" * 40 + b"\n"
            with self.assertRaises(ValueError):
                CLI["main"]()
            prompt.assert_not_called()
            factory.assert_not_called()
            git.return_value.stdout = (REV + "\n").encode()
            CLI["main"]()
            self.assertEqual(git.call_args.kwargs["cwd"], ROOT)
            self.assertNotIn(TOKEN, repr(git.call_args))
            factory.assert_called_once_with("shiratori3/wsl-agent-image-seeds", "shiratori3", TOKEN, write=True)
            publish.assert_called_once_with(factory.return_value, "debian-13", REV, Path("baseline"), "b" * 64,
                                            Path("debian13-agent.tar.gz"), "c" * 64, local_package_id=123)
            self.assertEqual(json.loads(output.getvalue()), publish.return_value)

    def test_invalid_input_redacted(self):
        for extra in (["--token", TOKEN], ["--package-id", "0"], ["--revision", "main"],
                      ["--baseline-sha256", "bad"], ["--seed-sha256", "bad"], ["--registry", "example.invalid"]):
            result = subprocess.run([sys.executable, "-IB", *self.argv, "--token-stdin", *extra],
                                    input=TOKEN.encode(), capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertNotIn(TOKEN.encode(), result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)
