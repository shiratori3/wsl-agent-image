"""离线验证共享服务选择，测试中不访问用户注册表、网络和 systemd。"""

import contextlib
import errno
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
APPS = PROJECT / "assets/apps"
loader = importlib.machinery.SourceFileLoader("shared", str(APPS / "debian13-agent-opencode"))
shared = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(shared)


class SharedServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))
        self.enterContext(patch.object(shared, "HOME", root / "home"))
        self.enterContext(patch.object(shared, "RUNTIME", root / "run"))
        shared.RUNTIME.mkdir()
        self.config = shared.HOME / ".config/opencode/service.json"
        self.sock = self.enterContext(patch.object(shared.socket, "socket")).return_value.__enter__.return_value
        self.sock.getsockname.return_value = ("127.0.0.1", 52876)
        self.enterContext(patch.dict(os.environ, {"HOME": str(shared.HOME)}, clear=True))
        self.enterContext(patch.object(shared.os, "getuid", return_value=1000))
        self.enterContext(patch.object(shared.os, "geteuid", return_value=1000))
        self.marker = self.enterContext(patch.object(shared, "INITIALIZED"))
        self.marker.is_file.return_value = True
        self.run_process = self.enterContext(patch.object(shared.subprocess, "run"))
        self.enterContext(patch.object(shared.time, "sleep"))
        self.log = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.log))
        self.enterContext(contextlib.redirect_stderr(self.log))

    def simulate(self, args, *codes, generated='{"port":52876}', race=None):
        responses = iter(codes)

        def run(argv, **kwargs):
            code = next(responses)
            if isinstance(code, subprocess.TimeoutExpired):
                raise code
            if isinstance(code, bytes):
                self.assertEqual(argv, ["/usr/bin/systemctl", "--user", "show", "--property=ActiveState",
                                        "--value", shared.UNIT])
                return subprocess.CompletedProcess([], 0, code)
            if argv[0] == shared.HOME / ".local/bin/opencode":
                self.assertEqual(argv[1:], ["service", "set", "port", "52876"])
                root = kwargs["cwd"]
                self.assertEqual(root.parent, shared.RUNTIME)
                self.assertEqual(kwargs["env"], {"HOME": str(root), "PATH": "/usr/bin:/bin",
                                                 "TMPDIR": str(root / "scratch"),
                                                 "XDG_STATE_HOME": str(root / "state"),
                                                 "XDG_CONFIG_HOME": str(root / "config")})
                self.assertTrue((root / "scratch").is_dir())
                target = root / "config/opencode/service.json"
                target.parent.mkdir(parents=True)
                target.write_text(generated)
                if race:
                    race()
            return subprocess.CompletedProcess([], code)

        self.run_process.side_effect = run
        result = shared.main([args])
        for call in self.run_process.call_args_list:
            argv = call.args[0]
            if argv[0] == shared.NODE:
                self.assertEqual(call.kwargs["cwd"], shared.PASEO)
                self.assertEqual(argv[-1], shared.DISCOVER)
            elif argv[0] == "/usr/bin/systemctl":
                self.assertIn(argv[2], ("show", "start"))
                self.assertEqual(call.kwargs["env"]["XDG_RUNTIME_DIR"], str(shared.RUNTIME))
            else:
                self.assertEqual(argv[0], shared.HOME / ".local/bin/opencode")
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stdout"], subprocess.PIPE if argv[0] == "/usr/bin/systemctl"
                             else subprocess.DEVNULL)
            self.assertGreater(call.kwargs["timeout"], 0)
        self.assertEqual(self.run_process.call_count, len(codes))
        return result

    def test_no_launch_before_init_or_as_root_or_explicit_server(self):
        self.marker.is_file.return_value = False
        self.assertEqual(self.simulate("ready"), 1)
        self.marker.is_file.return_value = True
        with patch.object(shared.os, "geteuid", return_value=0):
            self.assertEqual(self.simulate("ready"), 1)
        os.environ["PASEO_OPENCODE_SERVER_URL"] = "https://example.invalid"
        self.assertEqual(self.simulate("ready"), 1)
        self.assertNotIn("example.invalid", self.log.getvalue())

    def test_existing_and_read_only_status(self):
        for mode, code, expected in (("ready", 0, 0), ("status", 0, 0), ("status", 3, 1),
                                     ("ready", 2, 1), ("ready", 1, 1)):
            self.run_process.reset_mock()
            self.assertEqual(self.simulate(mode, code), expected)
            self.assertEqual(self.run_process.call_args.args[0][0], shared.NODE)

    def test_cold_wait_and_racing_owner(self):
        for codes in ((3, 3, b"inactive", 0, 3, 0), (3, 3, b"failed", 1, 0)):
            self.run_process.reset_mock()
            self.assertEqual(self.simulate("ready", *codes), 0)
            self.assertIn("just -g service paseo restart", self.log.getvalue())
            calls = self.run_process.call_args_list
            self.assertEqual([c.args[0][0] for c in calls], [shared.NODE] * 2 + ["/usr/bin/systemctl"] * 2
                             + [shared.NODE] * (len(codes) - 4))
            self.sock.bind.assert_called_with(("127.0.0.1", 49374))
            self.assertFalse(self.config.exists())

    def test_locked_recheck_and_unregistered_unit(self):
        for codes in ((3, 0), (3, 4, 0), (3, 3, b"activating", 0), (3, 3, b"active", 3, 0)):
            self.run_process.reset_mock()
            self.assertEqual(self.simulate("ready", *codes), 0)
            self.sock.bind.assert_not_called()

    def test_lock_timeout_does_not_start_or_reconfigure(self):
        with (shared.RUNTIME / f"{shared.UNIT}.lock").open("a") as lock:
            shared.fcntl.flock(lock, shared.fcntl.LOCK_EX)
            with patch.object(shared.time, "monotonic", side_effect=[0, 16]):
                self.assertEqual(self.simulate("ready", 3), 1)
        self.sock.bind.assert_not_called()
        self.assertIn("预检超时", self.log.getvalue())

    def test_conflict_isolated_publish_and_reuse(self):
        os.environ["OPENCODE_SERVER_PASSWORD"] = "private-fixture"
        busy = OSError(errno.EADDRINUSE, "busy")
        self.sock.bind.side_effect = [busy, busy, None, busy]
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 3, b"inactive", 0, 0), 0)
        self.assertEqual([c.args[0] for c in self.sock.bind.call_args_list],
                         [("127.0.0.1", p) for p in (49374, 0, 0, 49374)])
        self.assertEqual(json.loads(self.config.read_bytes()), {"port": 52876})
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private-fixture", self.log.getvalue())
        self.assertFalse(any(p.is_dir() for p in shared.RUNTIME.iterdir()))
        self.run_process.reset_mock()
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 0), 0)
        self.assertEqual(self.sock.bind.call_count, 4)

    def test_preserve_user_settings_and_redirects(self):
        self.config.parent.mkdir(parents=True)
        for data in ('{"port":49374}', '{"password":"private-fixture"}', "invalid"):
            self.config.write_text(data)
            self.run_process.reset_mock()
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 0), 0)
            self.assertEqual(self.config.read_text(), data)
        self.config.unlink()
        self.config.symlink_to("absent")
        self.run_process.reset_mock()
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 0), 0)
        self.assertTrue(self.config.is_symlink())
        for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "OPENCODE_CONFIG_DIR", "OPENCODE_TEST_HOME"):
            self.run_process.reset_mock()
            with patch.dict(os.environ, {key: "/other"}):
                self.assertEqual(self.simulate("ready", 3, 3, b"inactive"), 1)
        self.sock.bind.assert_not_called()
        self.assertNotIn("private-fixture", self.log.getvalue())

    def test_unknown_bind_error_and_exhaustion(self):
        self.sock.bind.side_effect = PermissionError()
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive"), 1)
        self.run_process.reset_mock()
        self.sock.bind.reset_mock()
        self.sock.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive"), 1)
        self.assertEqual(self.sock.bind.call_count, 4)
        self.assertFalse(self.config.exists())

    def test_no_publish_on_invalid_output_or_new_owner(self):
        busy = OSError(errno.EADDRINUSE, "busy")
        for data in ('{"port":123}', '{"port":52876,"password":"private-fixture"}', 'invalid',
                     '{"port":52876.0}', '{"port":52876,"port":52876}'):
            self.run_process.reset_mock()
            self.sock.bind.side_effect = [busy, None]
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, generated=data), 1)
            self.assertFalse(self.config.exists())
        self.assertNotIn("private-fixture", self.log.getvalue())
        for codes in ((0,), (3, b"active", 0)):
            self.run_process.reset_mock()
            self.sock.bind.side_effect = [busy, None]
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, *codes), 0)
            self.assertFalse(self.config.exists())

        def concurrent_write():
            self.config.parent.mkdir(parents=True)
            self.config.write_text("concurrent")

        self.run_process.reset_mock()
        self.sock.bind.side_effect = [busy, None, busy]
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 3, b"inactive", race=concurrent_write), 1)
        self.assertEqual(self.config.read_text(), "concurrent")

    def test_two_instances_see_free_then_loser_rechecks_once(self):
        busy = OSError(errno.EADDRINUSE, "busy")
        self.sock.bind.side_effect = [None, busy, busy, None, busy]
        with patch.object(shared.time, "monotonic", side_effect=[0, 0, 21, 21, 22, 23]):
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, b"failed",
                                           3, b"failed", 0, 3, b"failed", 0, 0), 0)
        self.assertEqual(json.loads(self.config.read_bytes()), {"port": 52876})
        self.assertEqual(self.log.getvalue().count("重新预检一次"), 1)

    def test_probe_timeout_only_rechecks_at_deadline(self):
        timeout = subprocess.TimeoutExpired("private-fixture", 0.001)
        with patch.object(shared.time, "monotonic", side_effect=[0, 0, 1, 5]):
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, timeout), 1)
        self.run_process.reset_mock()
        self.sock.bind.side_effect = [None, OSError(errno.EADDRINUSE, "busy")]
        with patch.object(shared.time, "monotonic", side_effect=[0, 0, 19.999, 20, 20, 20]):
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, timeout, b"failed", 0), 0)
        self.assertEqual(self.log.getvalue().count("重新预检一次"), 1)
        self.assertNotIn("private-fixture", self.log.getvalue())

    def test_slow_owner_is_not_replaced(self):
        self.assertEqual(self.simulate("ready", 4, 4, 0), 0)
        self.assertTrue(all(c.args[0][0] == shared.NODE for c in self.run_process.call_args_list))

    def test_start_failure_and_deadline_no_stop(self):
        self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 1, 3), 1)
        self.run_process.reset_mock()
        with patch.object(shared.time, "monotonic", side_effect=[0, 0, 1, 21]):
            self.assertEqual(self.simulate("ready", 3, 3, b"inactive", 0, 3, b"active"), 1)
        self.run_process.side_effect = subprocess.TimeoutExpired("private-fixture", 4)
        self.assertEqual(shared.main(["ready"]), 1)
        self.assertNotIn("private-fixture", self.log.getvalue())


class IntegrationTests(unittest.TestCase):
    def test_paseo_selects_after_password_and_optional_preflight(self):
        paseo = (APPS / "paseo.service").read_text()
        self.assertIn("ConditionPathExists=/etc/debian13-agent-initialized", paseo)
        steps = [line for line in paseo.splitlines() if line.startswith("ExecStart")]
        self.assertEqual(steps, ["ExecStartPre=%h/.local/bin/paseo-password --init",
                                 "ExecStartPre=-/usr/local/bin/debian13-agent-opencode ready",
                                 "ExecStart=%h/.local/share/pnpm/bin/paseo daemon run --home %h/.paseo"])
        self.assertNotIn("PASEO_OPENCODE_SERVER", paseo)
        self.assertNotIn("opencode", json.loads((APPS / "paseo.json").read_text())["agents"]["providers"])
        unit = (APPS / shared.UNIT).read_text()
        self.assertIn("ConditionPathExists=/etc/debian13-agent-initialized", unit)
        self.assertIn("ExecStart=%h/.local/bin/opencode serve --service\n", unit)
        for value in ("ExecStop", "PartOf=", "WantedBy=", "--port", "PASSWORD"):
            self.assertNotIn(value, unit)
        for value in ("Service.ensure", "Service.stop", "service.json"):
            self.assertNotIn(value, shared.DISCOVER)
        lock = json.loads((PROJECT / "lib/app-locks/paseo/package-lock.json").read_bytes())["packages"]
        self.assertEqual(lock["node_modules/@getpaseo/server"]["dependencies"]["@opencode/client"], "2.0.10")
        self.assertEqual(lock["node_modules/@opencode/client"]["version"], "2.0.10")
        self.assertIn("/22.23.1/", str(shared.NODE))

    @unittest.skipUnless(shutil.which("node"), "需要 Node 验证服务发现脚本")
    def test_discover_contract_without_network(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))
        client = root / "node_modules/@opencode/client"
        client.mkdir(parents=True)
        (client / "package.json").write_text('{"type":"module","exports":{"./service":"./service.js"}}')
        (client / "service.js").write_text("""
// 在导入阶段替换传输层，确保测试不会发送网络请求。
globalThis.fetch = async (url, options) => {
  if (url.hostname === "example.invalid" || options.redirect !== "error") {
    process.exit(99);
  }
  if (process.env.VERSION === "refused") throw new Error("拒绝", {cause: {code: "ECONNREFUSED"}});
  if (process.env.VERSION === "slow") throw new Error("等待超时");
};
export const Service = {
  async discover({version}) {
    if (!process.env.VERSION) return;
    try { await fetch(new URL("/api/info", process.env.URL), {}); } catch { return; }
    if (process.env.VERSION && version(process.env.VERSION))
      return { url: process.env.URL, auth: { password: "must-not-print" } };
  }
};
""")
        for version, host, expected in (("", "localhost", 3), ("2.0.9", "localhost", 2),
                                        ("2.6.7", "127.0.0.1", 0), ("2.0.10", "[::1]", 0),
                                        ("3.0.0", "localhost", 2), ("2.4.5", "example.invalid", 2),
                                        ("slow", "localhost", 4), ("refused", "localhost", 3)):
            result = subprocess.run([shutil.which("node"), "--input-type=module", "--eval", shared.DISCOVER],
                                    cwd=root, capture_output=True, timeout=5,
                                    env={"HOME": str(root), "VERSION": version, "URL": f"http://{host}:1234"})
            self.assertEqual((result.returncode, result.stdout, result.stderr), (expected, b"", b""))
