"""离线检查 Colab 调度、运行层信任传递和交付边界。"""

import argparse
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/colab_build.py"
spec = importlib.util.spec_from_file_location("colab_build", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
PIN = "a" * 64


class ColabBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.delivery = self.work / "delivery"
        self.args = argparse.Namespace(profile="agent", include_windows_assets=False,
                                       skip_verify=False, allow_no_landlock=False)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.run_command = self.enterContext(patch.object(build, "run"))

    def base_package(self):
        image = runpy.run_path(str(ROOT / "image.py"), init_globals={"PROFILE": self.args.profile})
        (self.delivery / "files").mkdir(parents=True)
        (self.delivery / image["SPEC"]["archive"]).write_bytes(b"rootfs")
        image["write_delivery"](self.delivery)

    def test_agent_default(self):
        self.base_package()
        build.assemble(self.work, self.args)
        target = ("--distro", "debian-13", "--profile", "agent")
        cache = self.work / "cache"
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
        seed = self.work / "verified"
        pre = (*build.PYTHON, "scripts/prefetch_public.py", *target, "--cache", cache)
        self.assertEqual(build.RELEASE, runpy.run_path(str(ROOT / "lib/public_seed.py"))["HISTORICAL_RELEASE"])
        self.assertEqual(self.run_command.call_args_list, [
            call(*build.PYTHON, "scripts/pull_public_core.py", "--release-sha256", build.RELEASE,
                 "--output", seed),
            call(*pre), call(*pre, "--check-only"),
            call(*build.IMAGE, "archive", *target, "--seed", seed / "debian13-public-seed.tar.gz",
                 "--public-release-sha256", build.RELEASE, "--cache", cache, "--output", self.delivery),
            call(*build.IMAGE, "verify", *target, self.delivery / "files/debian13-agent.tar.gz"),
            call("sha256sum", "-c", "files/SHA256SUMS.txt", cwd=self.delivery),
        ])

    def test_skip_does_not_allow_extra_files(self):
        self.args.profile = "core"
        self.args.skip_verify = True
        self.base_package()
        (self.delivery / "files/unexpected").touch()
        with self.assertRaisesRegex(ValueError, "文件集合"):
            build.assemble(self.work, self.args)

    def test_full_explicit_exception_and_windows(self):
        self.args = argparse.Namespace(profile="full", include_windows_assets=True,
                                       skip_verify=True, allow_no_landlock=True)
        self.run_command.return_value = f"日志\nRUNTIME_SHA256={PIN}\n"
        build.assemble(self.work, self.args)
        calls = self.run_command.call_args_list
        self.assertEqual(len(calls), 9)
        self.assertEqual(calls[2].args[-1], "--check-only")
        windows = self.work / "windows"
        self.assertEqual(calls[3], call(*build.WINDOWS, "prepare", "--distro", "debian-13",
                                        "--cache", self.work / "windows-cache", "--output", windows))
        runtime = ("--runtime", self.work / "runtime", "--runtime-sha256", PIN)
        self.assertEqual(calls[4], call(*build.IMAGE, "build-runtime", "--cache", self.work / "cache",
                                        "--output", self.work / "runtime", "--allow-no-landlock", capture=True))
        target = ("--distro", "debian-13", "--profile", "full")
        self.assertEqual(calls[5:], [
            call(*build.IMAGE, "verify-runtime", *runtime),
            call(*build.IMAGE, "archive", *target, "--seed", self.work / "verified/debian13-public-seed.tar.gz",
                 "--public-release-sha256", build.RELEASE, "--cache", self.work / "cache",
                 *runtime, "--output", self.delivery),
            call(*build.WINDOWS, "attach", *target, "--source", windows, "--delivery", self.delivery),
            call(*build.WINDOWS, "verify", *target, self.delivery),
        ])

    def test_windows_prepare_failure_stops_before_runtime(self):
        self.args.profile = "full"
        self.args.include_windows_assets = self.args.allow_no_landlock = True
        self.run_command.side_effect = [None, None, None, subprocess.CalledProcessError(1, "prepare")]
        with self.assertRaises(subprocess.CalledProcessError):
            build.assemble(self.work, self.args)
        self.assertEqual(self.run_command.call_count, 4)
        self.assertEqual(self.run_command.call_args.args[:4], (*build.WINDOWS, "prepare"))

    def test_full_never_retries_without_landlock(self):
        self.args.profile = "full"
        self.run_command.side_effect = [None, None, None, subprocess.CalledProcessError(1, "build-runtime")]
        with self.assertRaises(subprocess.CalledProcessError):
            build.assemble(self.work, self.args)
        self.assertEqual(self.run_command.call_count, 4)
        self.assertNotIn("--allow-no-landlock", self.run_command.call_args.args)

    def test_bad_runtime_pin_stops_before_verify(self):
        for log in ("", "RUNTIME_SHA256=123", f"RUNTIME_SHA256={PIN}\n" * 2):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "RUNTIME_SHA256"):
                self.run_command.return_value = log
                build.build_runtime(self.work / "cache", self.work / "runtime", False)
        self.assertEqual(self.run_command.call_count, 3)

    def test_cli_rejects_abbreviated_or_irrelevant_opt_out(self):
        for profile, option in (("full", "--allow-no"), ("agent", "--allow-no-landlock")):
            result = subprocess.run([sys.executable, "-IBS", SCRIPT, "--profile", profile, option],
                                    cwd=self.work, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(option, result.stderr)
        self.assertFalse((self.work / ".tmp").exists())

    def test_cli_refuses_existing_workspace_before_running_children(self):
        script = self.work / "scripts/colab_build.py"
        script.parent.mkdir()
        script.write_bytes(SCRIPT.read_bytes())
        delivery = self.work / ".tmp/colab/delivery"
        delivery.mkdir(parents=True)
        result = subprocess.run([sys.executable, "-IBS", script, "--profile", "agent"],
                                cwd=self.work, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(delivery.parent.iterdir()), [delivery])
