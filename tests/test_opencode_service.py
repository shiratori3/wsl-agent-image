"""离线验证共享服务选择，测试中不访问用户注册表、网络和 systemd。"""

import contextlib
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

    def simulate(self, args, *codes):
        self.run_process.side_effect = [subprocess.CompletedProcess([], code) for code in codes]
        result = shared.main([args])
        for call in self.run_process.call_args_list:
            argv = call.args[0]
            if argv[0] == shared.NODE:
                self.assertEqual(call.kwargs["cwd"], shared.PASEO)
                self.assertEqual(argv[-1], shared.DISCOVER)
            else:
                self.assertEqual(argv, ["/usr/bin/systemctl", "--user", "start", shared.UNIT])
                self.assertEqual(call.kwargs["env"]["XDG_RUNTIME_DIR"], "/run/user/1000")
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stdout"], subprocess.DEVNULL)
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
        for codes in ((3, 0, 3, 0), (3, 1, 0)):
            self.run_process.reset_mock()
            self.assertEqual(self.simulate("ready", *codes), 0)
            self.assertIn("just -g service paseo restart", self.log.getvalue())
            calls = self.run_process.call_args_list
            self.assertEqual([c.args[0][0] for c in calls], [shared.NODE, "/usr/bin/systemctl"]
                             + [shared.NODE] * (len(codes) - 2))

    def test_slow_owner_is_not_replaced(self):
        self.assertEqual(self.simulate("ready", 4, 4, 0), 0)
        self.assertTrue(all(c.args[0][0] == shared.NODE for c in self.run_process.call_args_list))

    def test_start_failure_and_deadline_no_stop(self):
        self.assertEqual(self.simulate("ready", 3, 1, 3), 1)
        self.run_process.reset_mock()
        with patch.object(shared.time, "monotonic", side_effect=[0, 1, 16]):
            self.assertEqual(self.simulate("ready", 3, 0, 3), 1)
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
                                        ("2.4.5", "127.0.0.1", 0), ("2.0.10", "[::1]", 0),
                                        ("3.0.0", "localhost", 2), ("2.4.5", "example.invalid", 2),
                                        ("slow", "localhost", 4), ("refused", "localhost", 3)):
            result = subprocess.run([shutil.which("node"), "--input-type=module", "--eval", shared.DISCOVER],
                                    cwd=root, capture_output=True, timeout=5,
                                    env={"HOME": str(root), "VERSION": version, "URL": f"http://{host}:1234"})
            self.assertEqual((result.returncode, result.stdout, result.stderr), (expected, b"", b""))
