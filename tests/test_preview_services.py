"""服务摘要预览只允许固定的离线数据与命令。"""

from contextlib import redirect_stdout
from io import StringIO
import os
import subprocess
import unittest
from unittest.mock import patch

import preview_services


class PreviewServicesTests(unittest.TestCase):
    def preview(self, args, mode, *, failed=False, expected=0):
        output = StringIO()
        with redirect_stdout(output):
            status = preview_services.show(args, mode, failed=failed)
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def test_modes_and_summaries(self):
        for mode in ("none", "windows", "panel", "mihomo", "standby"):
            for args in (["--services"], ["--services", "--wait"], ["--panel-summary"],
                         ["--footer"], ["--panel-footer"]):
                with self.subTest(mode=mode, args=args):
                    text = self.preview(args, mode)
                    ready = mode in ("panel", "mihomo")
                    services = args[0] in ("--services", "--panel-summary")
                    footer = "--wait" not in args
                    self.assertEqual("Paseo [运行中] http://localhost:6768/" in text, services)
                    self.assertNotIn("网关 3426 已就绪", text)
                    self.assertNotIn("开始开发：", text)
                    self.assertEqual("带密钥打开：just -g service magpie open" in text, "--wait" in args)
                    self.assertNotIn("内存", text)
                    self.assertEqual("已安装，未选用" in text, services and mode == "standby")
                    self.assertEqual("Mihomo（仅面板）" in text, services and mode == "panel")
                    self.assertEqual("127.0.0.1:7890" in text, services and mode == "mihomo")
                    self.assertEqual("9090/ui/" in text, services and ready)
                    self.assertEqual("面板密钥请勿转发" in text, ready and args == ["--panel-summary"])
                    self.assertEqual("完整清单：just -g list" in text, footer)
                    self.assertEqual("Clash 订阅：" in text, footer and (ready or mode == "standby"))
                    self.assertEqual("just -g passwd zashboard reset" in text, footer and ready)
                    reveal = ready and args[0] in ("--panel-summary", "--panel-footer")
                    self.assertEqual(text.count("Zashboard 密钥：DEMO-ZASHBOARD-KEY"), int(reveal))

    def test_login_is_short_and_never_displays_a_panel_secret(self):
        for mode in ("none", "panel", "mihomo"):
            text = self.preview(["--login"], mode)
            self.assertLessEqual(len(text.splitlines()), 5)
            self.assertIn("服务详情：just -g services", text)
            self.assertEqual("just -g passwd zashboard show" in text, mode != "none")
            self.assertNotIn("DEMO-", text)
            self.assertNotIn("chezmoi", text)
        self.assertIn("启动面板", self.preview(["--login"], "panel", failed=True))

    def test_memory_timeout_does_not_block_initialization(self):
        stubs = preview_services._STUBS.replace("timeout() {", "timeout() {\n  if [[ $1 == 2 ]]; then return 124; fi")
        with patch.object(preview_services, "_STUBS", stubs):
            text = self.preview(["--services", "--wait"], "none")
        self.assertIn("内存限制尚未确认，不影响初始化", text)
        self.assertNotIn("软阈值", text)

    def test_first_summary_omits_unavailable_service_links(self):
        stubs = preview_services._STUBS.replace("bash) return 0", "bash) [[ $6 == 3431 ]]")
        with patch.object(preview_services, "_STUBS", stubs):
            text = self.preview(["--services", "--wait"], "none", expected=1)
        self.assertIn("Paseo [端口未就绪：6768]", text)
        self.assertIn("Magpie Web [端口未就绪：3426]", text)
        self.assertNotIn("localhost:", text)
        self.assertNotIn("magpie open", text)

    def test_failed_mihomo_skips_wait_and_never_reveals_secret(self):
        for mode in ("mihomo", "panel"):
            text = self.preview(["--services", "--wait"], mode, failed=True, expected=int(mode == "mihomo"))
            self.assertIn("[启动失败]", text)
            self.assertEqual("请检查：just -g service status mihomo.service" in text, mode == "mihomo")
            self.assertEqual("启动面板：" in text, mode == "panel")
            for args in (["--panel-summary"], ["--panel-footer"]):
                text = self.preview(args, mode, failed=True)
                for unexpected in ("DEMO-ZASHBOARD-KEY", "just -g passwd zashboard show", "9090", "7890"):
                    self.assertNotIn(unexpected, text)

    def test_host_environment_is_not_forwarded(self):
        with patch.dict(os.environ, {"BASH_ENV": "/dev/null", "SECRET": "HOST-SECRET",
                                     "BASH_FUNC_python3%%": "() { echo HOST-SECRET; }"}), \
                patch.object(subprocess, "run", wraps=subprocess.run) as run:
            text = self.preview(["--panel-summary"], "panel")
        self.assertNotIn("HOST-SECRET", text)
        self.assertIn("DEMO-ZASHBOARD-KEY", text)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ["/bin/bash", "--noprofile", "--norc", "-c"])
        self.assertNotIn("/usr/bin/python3", command[4])
        self.assertEqual(run.call_args.kwargs["env"],
                         {"PATH": "/dev/null", "PREVIEW_MODE": "panel", "PREVIEW_FAILED": "no"})

    def test_unknown_inputs_and_changed_script_abort_before_bash(self):
        with patch.object(subprocess, "run") as run:
            for args, mode in [(["--secret"], "panel"), ([], "none"), (["--services"], "$(id)"),
                               (["--services", "--wait", "--footer"], "windows")]:
                with self.assertRaises(ValueError):
                    preview_services.show(args, mode)
            with patch.object(preview_services, "_HELP") as helper:
                helper.read_bytes.return_value = b"/bin/false\nif (( $# != 0 )); then\n"
                with self.assertRaisesRegex(RuntimeError, "离线替身"):
                    preview_services.show(["--services"], "none")
            run.assert_not_called()
