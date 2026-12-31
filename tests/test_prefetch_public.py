"""独立预取入口：全程使用合成输入，不访问上游或个人配置。"""

from contextlib import redirect_stdout
import hashlib
import http.client
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/prefetch_public.py"
P = runpy.run_path(str(CLI))
INPUTS = P["INPUTS"]
Cache = P["Cache"]


class PrefetchTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="prefetch-test.")))
        self.cache = self.work / "cache"
        self.cache.mkdir(mode=0o700)
        self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError("禁止联网")))

    def invoke(self, profile, check_only, distro="debian-13"):
        with redirect_stdout(io.StringIO()) as stdout:
            P["prefetch"](profile, self.cache, check_only, distro)
        return stdout.getvalue()

    def test_cli_no_credentials_and_no_writes_when_missing(self):
        for args, status in [(["--profile", "full", "--check-only"], 1),
                             (["--profile", "core", "--distro", "ubuntu-24.04", "--check-only"], 1),
                             (["--profile", "core", "--distro", "secret"], 2),
                             (["--profile", "core", "--distro", "debian-13", "--distro", "ubuntu-24.04"], 2),
                             (["--profile", "other"], 2),
                             (["--profile", "core", "--token", "secret"], 2)]:
            result = subprocess.run([sys.executable, "-IBS", CLI, "--cache", self.cache, *args],
                                    capture_output=True, timeout=20)
            self.assertEqual(result.returncode, status, result.stderr)
            self.assertNotIn(b"secret", result.stderr)
            self.assertEqual(list(self.cache.iterdir()), [])

    def test_empty_cache_binds_product_and_preserves_archive_layout(self):
        for distro, other in (("debian-13", "ubuntu-24.04"), ("ubuntu-24.04", "debian-13")):
            with self.subTest(distro=distro):
                self.cache = self.work / ("arbitrary" if distro == "debian-13" else "another")
                self.cache.mkdir(mode=0o700)
                args = [str(CLI), "--profile", "core", "--cache", str(self.cache)]
                if distro != "debian-13":
                    args.extend(["--distro", distro])
                files = {"apps/one": ("unused", hashlib.sha256(b"raw").hexdigest())}
                with (patch.dict(INPUTS, inventory=lambda p: files, bundles=lambda: {}),
                      patch.object(Cache, "fetch", lambda c, n, u, d: c.store(n, b"raw", d)),
                      patch.object(sys, "flags", Mock(isolated=1, dont_write_bytecode=1, no_site=1)),
                      patch("os.umask"),
                      patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as stdout):
                    P["main"]()
                    self.assertIn(f"发行版={distro}", stdout.getvalue())
                    marker = self.cache / f".prefetch-{distro}"
                    self.assertEqual(list(marker.iterdir()), [])
                    self.assertEqual(marker.stat().st_mode & 0o777, 0o700)
                    self.assertEqual((self.cache / "apps/one").read_bytes(), b"raw")
                    self.assertEqual(sum(p.is_file() for p in self.cache.rglob("*")), 1)
                    with patch("os.mkdir", side_effect=AssertionError), patch.object(Cache, "fetch") as fetch:
                        self.invoke("core", True, distro)
                        for check in (False, True):
                            with self.assertRaises(P["InvalidInput"]):
                                self.invoke("core", check, other)
                        fetch.assert_not_called()

    def test_build_cache_compatibility_and_mixed_layouts(self):
        debian = INPUTS["NATIVE"]["BASE"]
        ubuntu = P["TARGETS"]["NOBLE_BASE"]
        with (patch.dict(INPUTS, inventory=lambda p: {}, bundles=lambda: {}),
              patch.object(Cache, "fetch", side_effect=AssertionError)):
            (self.cache / "apps").mkdir(mode=0o700)
            self.invoke("core", True)
            with self.assertRaises(P["InvalidInput"]):
                self.invoke("core", False, "ubuntu-24.04")
            for name in ("system", "metadata", "tools"):
                (self.cache / name).mkdir(mode=0o700)
            (self.cache / ubuntu).touch(mode=0o644)
            with patch("os.mkdir", side_effect=AssertionError):
                for check in (True, False):
                    self.invoke("agent", check, "ubuntu-24.04")
                    with self.assertRaises(P["InvalidInput"]):
                        self.invoke("agent", check)
            (self.cache / debian).touch()
            for distro in ("debian-13", "ubuntu-24.04"):
                with self.assertRaises(P["InvalidInput"]):
                    self.invoke("core", False, distro)
            (self.cache / debian).unlink()
            (self.cache / ubuntu).unlink()
            (self.cache / ubuntu).symlink_to(self.work)
            with self.assertRaises(P["InvalidInput"]):
                self.invoke("core", False, "ubuntu-24.04")

    def test_invalid_marker_and_unused_directory_rejected_before_fetch(self):
        marker = self.cache / ".prefetch-ubuntu-24.04"
        marker.mkdir(mode=0o700)
        with patch.object(Cache, "fetch") as fetch:
            for path in (marker / "extra", self.cache / "skills", self.cache / ".prefetch-debian-13"):
                path.symlink_to(self.work)
                with self.assertRaises(P["InvalidInput"]):
                    self.invoke("core", False, "ubuntu-24.04")
                path.unlink()
            marker.rmdir()
            marker.symlink_to(self.work)
            with self.assertRaises(P["InvalidInput"]):
                self.invoke("core", True, "ubuntu-24.04")
            fetch.assert_not_called()

    def test_profiles_reuse_and_read_only(self):
        for profile, count in (("core", 21), ("agent", 28), ("full", 62)):
            with self.subTest(profile=profile):
                files = INPUTS["inventory"](profile)
                self.assertEqual(len(files), count)
                self.assertEqual(len(INPUTS["bundles"]()), 2)
                data = {k: k.encode() for k in files}
                fake = {k: (url, hashlib.sha256(data[k]).hexdigest()) for k, (url, _) in files.items()}
                bundles = INPUTS["bundles"]()
                for name in [*fake, *bundles]:
                    path = self.cache / name
                    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
                    path.write_bytes(name.encode())
                    path.chmod(0o600)
                with (patch.dict(INPUTS, inventory=lambda p: fake, npm_inventory=lambda data: {}),
                      patch.dict(P["GIT"], verify=lambda raw, commit: None),
                      patch.object(Cache, "store", side_effect=AssertionError),
                      patch.object(Cache, "fetch", side_effect=AssertionError),
                      patch("subprocess.run", side_effect=AssertionError),
                      patch("tempfile.TemporaryDirectory", side_effect=AssertionError),
                      patch("os.mkdir", side_effect=AssertionError)):
                    self.assertIn(f"普通原件={count}", self.invoke(profile, True))
                    if profile != "full":
                        self.assertIn("npm=0", self.invoke(profile, False))

    def test_wrong_cache_rejected_before_fetch(self):
        for relative in ("ubuntu2404-agent-reproduce/apps", "debian13-agent-reproduce-windows",
                         "debian13-agent-reproduce-root-windows/subdir", "unrelated"):
            path = self.work / relative
            path.mkdir(parents=True, mode=0o700)
            if relative == "unrelated":
                (path / "notes").touch()
            with patch.object(Cache, "fetch", side_effect=AssertionError) as fetch:
                for check in (False, True):
                    with self.assertRaisesRegex(P["InvalidInput"], "Debian 13"):
                        P["prefetch"]("core", path, check)
                fetch.assert_not_called()

        for relative in ("debian13-agent-reproduce/subdir", "ubuntu2404-agent-reproduce-windows",
                         "ubuntu2404-agent-reproduce-root-windows/subdir"):
            path = self.work / relative
            path.mkdir(parents=True, mode=0o700)
            with self.assertRaisesRegex(P["InvalidInput"], "Ubuntu 24.04"):
                P["prefetch"]("core", path, False, "ubuntu-24.04")
            self.assertEqual(list(path.iterdir()), [])

    def test_termination_reaps_git_and_workspace(self):
        # 在独立解释器内中断 Git 等待路径，不对测试进程或真实 Git 发送信号。
        code = """
import os, runpy, signal, subprocess, sys
from unittest.mock import patch
p = runpy.run_path(sys.argv[1])
p['INPUTS']['inventory'] = lambda profile: {}
sys.argv = sys.argv[1:]
children = []
original = subprocess.Popen
def blocked(cmd, **kwargs):
    child = original([sys.executable, '-IBS', '-c', 'import signal; signal.pause()'], **kwargs)
    children.append(child)
    child.communicate = lambda *a, **kw: os.kill(os.getpid(), signal.SIGTERM)
    return child
with patch('subprocess.Popen', blocked):
    try:
        p['main']()
    except KeyboardInterrupt:
        pass
assert len(children) == 1 and children[0].returncode == -signal.SIGKILL
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", code, CLI,
                                 "--profile", "core", "--cache", self.cache],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.cache.iterdir()), [self.cache / ".prefetch-debian-13"])

    def test_bundle_race_verifies_existing_commit(self):
        name, (url, commit) = next(iter(INPUTS["bundles"]().items()))
        target = self.cache / name

        def fetch(*args):
            target.parent.mkdir(mode=0o700, exist_ok=True)
            target.write_bytes(b"winner")
            target.chmod(0o600)
            return b"other pack"

        verify = Mock()
        with (patch.dict(INPUTS, inventory=lambda profile: {}, bundles=lambda: {name: (url, commit)}),
              patch.dict(P["GIT"], fetch=fetch, verify=verify)):
            self.assertIn("Git=1", self.invoke("agent", False))
            verify.assert_called_once_with(b"winner", commit)
            self.assertEqual(target.read_bytes(), b"winner")
            target.unlink()
            verify.side_effect = ValueError("private")
            with self.assertRaisesRegex(P["InvalidInput"], "Git 缓存缺失或无效"):
                self.invoke("agent", False)
            self.assertEqual(target.read_bytes(), b"winner")

    def test_full_populates_missing_only_and_detects_corruption(self):
        better = INPUTS["BETTER_PATH"]
        files = {name: (url, hashlib.sha256(b"lock").hexdigest())
                 for name, (url, _) in INPUTS["inventory"]("full").items()}
        blobs = {}
        for i in range(882):
            data = str(i).encode()
            digest = hashlib.sha512(data).hexdigest()
            key = f"apps/npm/_cacache/content-v2/sha512/{digest[:2]}/{digest[2:4]}/{digest[4:]}"
            blobs[key] = (f"https://registry.npmjs.org/fake/-/fake-{i}.tgz", digest)
        calls = []

        def fetch(cache, name, url, digest):
            calls.append(name)
            raw = b"lock" if name in files else url.split("-")[-1].split(".")[0].encode()
            cache.store(name, raw, digest)

        def npm(source):
            self.assertEqual(source, b"lock")
            return blobs

        with (patch.dict(INPUTS, inventory=lambda p: files, npm_inventory=npm),
              patch.dict(P["GIT"], fetch=lambda *args: b"bundle", verify=lambda *args: None),
              patch.object(Cache, "fetch", fetch),
              patch.dict(P["prefetch"].__globals__, check_skills=lambda *args: None)):
            self.assertIn("npm=882", self.invoke("full", False, "ubuntu-24.04"))
            self.assertEqual(calls[0], better)
            self.assertCountEqual(calls, [*files, *blobs])
            self.assertEqual(sum(p.is_file() for p in self.cache.rglob("*")), 946)
            calls.clear()
            self.invoke("full", True, "ubuntu-24.04")
            self.invoke("full", False, "ubuntu-24.04")
            self.assertEqual(calls, [])
            first, second = list(blobs)[:2]
            (self.cache / first).unlink()
            (self.cache / second).write_bytes(b"bad")
            with self.assertRaises(P["InvalidInput"]):
                self.invoke("full", False, "ubuntu-24.04")
            self.assertFalse(calls)
            self.assertEqual((self.cache / second).read_bytes(), b"bad")

    def test_offline_skill_command_and_output_set(self):
        path = "skills/snapshot.tar.gz"
        files = {path: ("unused", hashlib.sha256(b"raw").hexdigest())}

        def prepare(cmd, **kwargs):
            self.assertEqual(cmd[:3], [sys.executable, "-IBS", str(ROOT / "prepare_skills.py")])
            self.assertIn("--offline", cmd)
            self.assertEqual((self.work / path).read_bytes(), b"raw")
            self.assertEqual(kwargs["env"]["PATH"], "/usr/bin:/bin")
            target = self.work / "magpie-skills"
            target.mkdir()
            for name in INPUTS["SKILLS"]:
                (target / (name + ".tar.gz")).touch()

        self.assertEqual(len(INPUTS["SKILLS"]), 28)
        with Cache(self.cache, False) as cache, patch("subprocess.run", side_effect=prepare) as call:
            cache.store(path, b"raw", files[path][1])
            P["check_skills"](cache, files, self.work)
            call.assert_called_once()

    def test_download_error_hides_remote_text(self):
        files = {"apps/one": ("https://example.invalid/?secret", "0" * 64)}
        with Cache(self.cache, False) as cache, patch.object(Cache, "fetch", side_effect=OSError("secret")):
            with self.assertRaises(P["InvalidInput"]) as raised:
                P["download"](cache, files, "apps/one")
            self.assertNotIn("secret", str(raised.exception))

    def test_cli_stderr_never_contains_rejected_redirect(self):
        code = """
import runpy, sys
from unittest.mock import patch
sys.argv = sys.argv[1:]
with patch("http.client.HTTPSConnection") as connect:
    r = connect.return_value.getresponse.return_value.__enter__.return_value
    r.status = 302
    r.headers.get_all.return_value = ["https://user:secret@invalid.invalid/private?sig=secret"]
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", code, CLI, "--profile", "agent",
                                 "--cache", self.cache], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertIn("阶段=跳转校验 主机=github.com HTTP=302", result.stderr)
        self.assertIn("原因=地址无效 目标主机=-", result.stderr)
        self.assertNotRegex(result.stderr + result.stdout, "private|secret|sig=|invalid.invalid|Traceback")

    def test_cli_huggingface_redirect_diagnostics(self):
        # 只替换清单和 HTTPS 响应，保留真实 CLI 的异常处理和输出。
        code = """
import hashlib, runpy, sys
from pathlib import Path
from unittest.mock import MagicMock, patch
location, status = sys.argv[1:3]
sys.argv = sys.argv[3:]
run = runpy.run_path
def load(path, *args, **kwargs):
    module = run(path, *args, **kwargs)
    if Path(path).name == "public_inputs.py":
        url = "https://huggingface.co/QuantumNous/astrlink-guard/resolve/main/int8/model.onnx"
        module["inventory"] = lambda profile: {"apps/model": (url, hashlib.sha256(b"public").hexdigest())}
        module["bundles"] = lambda: {}
    return module
redirect, final = MagicMock(), MagicMock()
redirect.__enter__.return_value.status = 302
redirect.__enter__.return_value.headers.get_all.return_value = [location]
final.__enter__.return_value.status = int(status)
final.__enter__.return_value.headers.get_all.return_value = [location] if status == "302" else []
final.__enter__.return_value.read.side_effect = [b"public", b""]
with patch("runpy.run_path", load), patch("http.client.HTTPSConnection") as connect:
    connect.return_value.getresponse.side_effect = [redirect, final]
    run(sys.argv[0], run_name="__main__")
"""
        host = "asia-southeast1.us.gcp.cdn.hf.co"
        signed = f"https://{host}/xet-bridge-us/{'a' * 24}/{'b' * 64}?X-Amz-Signature=secret"
        lfs = f"https://cdn-lfs-eu-1.hf.co/repos/aa/bb/{'a' * 64}/{'b' * 64}?Signature=secret"
        for location, status, expected, diagnostic in (
            (signed.replace(host, host + ".invalid"), 200, 1, "原因=主机未授权 目标主机=-"),
            (signed.replace(host, "private:secret@" + host), 200, 1, "原因=地址无效 目标主机=-"),
            (signed.replace("https:", "http:"), 200, 1, f"原因=协议无效 目标主机={host}"),
            (lfs.replace("/aa/", "/private/"), 200, 1, "原因=路径无效 目标主机=cdn-lfs-eu-1.hf.co"),
            (lfs, 302, 1, "原因=禁止中继 目标主机=cdn-lfs-eu-1.hf.co"),
            (signed, 404, 1, f"阶段=HTTP状态 主机={host} HTTP=404"),
            (signed, 200, 0, "OK 档位=agent"),
        ):
            with self.subTest(location=location, status=status):
                result = subprocess.run([sys.executable, "-IBS", "-c", code, location, str(status),
                                         CLI, "--profile", "agent", "--cache", self.cache],
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertIn(diagnostic, result.stderr if expected else result.stdout)
                self.assertNotRegex(result.stdout + result.stderr,
                                    "xet-bridge|/repos|a{24}|b{64}|Signature|private|secret|invalid|Traceback")
                if diagnostic.endswith("目标主机=-"):
                    self.assertNotIn(host, result.stdout + result.stderr)
                self.assertEqual((self.cache / "apps/model").exists(), expected == 0)

    def test_download_surfaces_only_safe_diagnostics(self):
        files = INPUTS["inventory"]("agent")
        name = "apps/bun-v1.4.2-linux-x64-baseline.zip"
        with Cache(self.cache, False) as cache, patch("http.client.HTTPSConnection") as connect:
            conn = connect.return_value
            redirect = conn.getresponse.return_value.__enter__.return_value
            redirect.status = 302
            redirect.headers.get_all.return_value = [
                "https://release-assets.githubusercontent.com/private?sig=secret"]
            conn.request.side_effect = [None, http.client.BadStatusLine("Authorization: secret")]
            with self.assertRaises(P["InvalidInput"]) as raised:
                P["download"](cache, files, name)
            text = str(raised.exception)
            self.assertIn(name, text)
            self.assertIn("主机=release-assets.githubusercontent.com", text)
            self.assertIn("异常=HTTPException", text)
            self.assertNotRegex(text, "private|sig=|Authorization|secret")

    def test_unsafe_cache_prevents_download(self):
        for name in ("apps", "components"):
            (self.cache / name).symlink_to(self.work)
            with patch.object(Cache, "fetch", side_effect=AssertionError) as fetch:
                with self.assertRaises(P["InvalidInput"]):
                    self.invoke("agent", False)
                fetch.assert_not_called()
            (self.cache / name).unlink()
