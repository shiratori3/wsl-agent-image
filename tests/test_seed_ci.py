"""离线核对手动工作流的授权边界、复用与摘要交接。"""

import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("seed_ci", ROOT / "lib/seed_ci.py")
CI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CI)
REV = "a" * 40
BASE = "b" * 64
CORE = "c" * 64
PIN = dict(distro="debian-13", recipe="e" * 64, revision="d" * 40, digest="sha256:" + "f" * 64, baseline_sha=BASE)
BRANCH = (dict(name="main", protected=True, commit=dict(sha=REV)), set())
START = "START 1/3 检查断网容器挂载权限和源码\n"
NAMESPACE = START + "SEED_PREFLIGHT_STEP=namespace\n"
DOWNLOAD = START + "OK 1/3 容器与源码\nSTART 2/3 获取锁定输入并构建应用\n"
ASSEMBLY = DOWNLOAD + "OK 2/3 锁定输入\nSTART 3/3 断网装配、封包与验收\n"


def failed(stdout="", stderr="", code=1, label=CI.GENERATE):
    return CI.diagnostic(label, subprocess.CalledProcessError(
        code, "保密命令", output=stdout.encode(), stderr=stderr.encode()))


class DiagnosticsTests(unittest.TestCase):
    def test_namespace_detail(self):
        for operation, detail, code in (
            ("unshare failed", "命名空间创建", 1),
            ("pidfd_open failed", "子进程管理（pidfd_open）", 1),
            ("fork failed", "子进程管理（fork）", 1),
            ("prctl failed", "子进程管理（prctl）", 1),
            ("cannot change root filesystem propagation", "根挂载递归 private 传播设置", 1),
            ("failed to execute bash", "执行 bash", 126),
        ):
            for error, symbol in (("Permission denied", "EACCES"), ("Operation not permitted", "EPERM")):
                stdout = "工作目录=/private\n" + NAMESPACE + "RESULT 失败；临时目录：已清理\n"
                stderr = (f"Downloading private\nunshare: {operation}: {error}\nSEED_PREFLIGHT_EXIT={code}\n"
                          "[debian13-agent-build] 预检失败：请检查装配镜像、源码、Docker 挂载权限及 AppArmor 策略\n")
                with self.subTest(operation, error=error):
                    for label in (CI.GENERATE, CI.ASSEMBLE):
                        status, message = failed(stdout, stderr, label=label)
                        self.assertEqual(status, 1)
                        self.assertEqual(message, f"种子步骤失败；阶段={label}；外层退出码=1；进度=1/3 权限预检"
                                                  f"；预检步骤=namespace；预检内部退出码={code}"
                                                  f"；命名空间分项={detail}；错误码={symbol}；类别=unshare 权限不足")
                    wrong = stderr.replace(f"EXIT={code}", f"EXIT={126 if code == 1 else 1}")
                    self.assertNotIn("命名空间分项", failed(stdout, wrong)[1])

    def test_namespace_ambiguous(self):
        line = "unshare: unshare failed: Operation not permitted\n"
        exit_line = "SEED_PREFLIGHT_EXIT=1\n"
        stderr = line + exit_line
        for log in ("", START, DOWNLOAD, ASSEMBLY, START + NAMESPACE, NAMESPACE * 2,
                    "SEED_PREFLIGHT_STEP=assets\n" + NAMESPACE, NAMESPACE + "SEED_PREFLIGHT_STEP=assets\n",
                    NAMESPACE + "SEED_PREFLIGHT_STEP=assets", NAMESPACE + "OK 1/3 容器与源码\n",
                    NAMESPACE + "START 3/3 断网装配、封包与验收\n", NAMESPACE + line,
                    NAMESPACE + exit_line, NAMESPACE + "::error::secret\n", NAMESPACE + "\ufffd\n"):
            with self.subTest(log=log):
                self.assertNotIn("命名空间分项", failed(log, stderr)[1])
        for err in ("", line, exit_line, exit_line + line, line + stderr, stderr + exit_line,
                    "unshare: fork failed: Permission denied\n" + stderr, stderr + "unshare: unknown",
                    stderr + "SEED_PREFLIGHT_EXIT=1", stderr.rstrip(), stderr.replace("=1", "=01"),
                    stderr.replace("=1", "=125"), stderr.replace("=1", "=1\r"), stderr.replace("failed", "unknown"),
                    stderr.replace("failed", "failed: secret"), stderr.replace("Operation", "operation"),
                    stderr.replace("permitted", "permitted "), "prefix " + stderr, stderr + "::notice::secret\n",
                    stderr + "SEED_PREFLIGHT_STEP=assets\n", stderr.replace("failed", "failed\x1b[0m"),
                    "mount: /tmp: permission denied.\n" + stderr, stderr + "unexpected error\n",
                    stderr.replace("Operation not permitted", "Permission denied: secret")):
            with self.subTest(err=err):
                message = failed(NAMESPACE, err)[1]
                for text in ("命名空间分项", "EACCES", "EPERM", "secret"):
                    self.assertNotIn(text, message)
        self.assertNotIn("命名空间分项", failed(NAMESPACE, stderr, code=125)[1])
        self.assertNotIn("命名空间分项", failed(NAMESPACE, stderr, label="验基线")[1])

    def test_preflight(self):
        generic = "预检失败：请检查装配镜像、源码、Docker 挂载权限及 AppArmor 策略\n"
        log = START
        for step in ("namespace", "assets", "tmpfs", "proc", "mknod"):
            log += f"SEED_PREFLIGHT_STEP={step}\n"
            status, message = failed(log, "SEED_PREFLIGHT_EXIT=125\n" + generic)
            self.assertEqual(status, 1)
            self.assertEqual(message, f"种子步骤失败；阶段=生成系统基线；外层退出码=1；进度=1/3 权限预检"
                                      f"；预检步骤={step}；预检内部退出码=125；类别=未分类")
        for bad in ("0\n", "256\n", "-1\n", "+1\n", "01\n", "125", "125\r\n", "125 ::error::\n",
                    "125\nSEED_PREFLIGHT_EXIT=125\n", "125\nSEED_PREFLIGHT_EXIT=恶意\n"):
            with self.subTest(bad):
                self.assertNotIn("内部退出码", failed(START, "SEED_PREFLIGHT_EXIT=" + bad)[1])
        for code in (1, 255):
            self.assertIn(f"内部退出码={code}", failed(START, f"SEED_PREFLIGHT_EXIT={code}\n")[1])

    def test_progress_order_and_injection(self):
        probes = "SEED_PREFLIGHT_STEP=namespace\nSEED_PREFLIGHT_EXIT=125\n"
        for log, stage in (("", ""), (DOWNLOAD, "2/3 下载锁定输入"), (ASSEMBLY, "3/3 断网装配")):
            message = failed(log + probes, probes, label=CI.ASSEMBLE)[1]
            self.assertIn(stage, message)
            self.assertNotIn("内部退出码", message)
            self.assertNotIn("预检步骤", message)
        log = ASSEMBLY
        for line, stage in (("START 基础系统", "基础系统"), ("OK 基础系统", "基础系统完成"),
                            ("START 应用制品", "应用制品"), ("OK 应用制品", "应用制品完成"),
                            ("START 收尾", "收尾"), ("OK 收尾", "封包与验收")):
            log += f"[debian13-agent-build] {line}\n"
            self.assertIn(f"进度=3/3 {stage}", failed(log + START + probes, probes, label=CI.ASSEMBLE)[1])
        for lines in ("SEED_PREFLIGHT_STEP=proc\nSEED_PREFLIGHT_STEP=assets\n", "SEED_PREFLIGHT_STEP=tmpfs\n" * 2,
                      "SEED_PREFLIGHT_STEP=proc\n", "SEED_PREFLIGHT_STEP=namespace\nSEED_PREFLIGHT_STEP=tmpfs\n",
                      "SEED_PREFLIGHT_STEP=mknod::error::secret\n", "SEED_PREFLIGHT_STEP=proc\r\n"):
            self.assertNotIn("预检步骤", failed(START + lines)[1])
        self.assertNotIn("进度", failed("::error::" + START + "START 3/3 断网装配、封包与验收\n")[1])
        self.assertNotIn("进度", failed(START, probes, label="Git 来源核对")[1])

    def test_error_categories(self):
        for error, category in (
            ("unshare: cannot change root filesystem propagation: Permission denied", "unshare 权限不足"),
            ("unshare: unshare failed: Operation not permitted", "unshare 权限不足"),
            ("mount: /tmp: permission denied.", "mount 权限不足"),
            ("mknod: /tmp/null: Operation not permitted", "mknod 权限不足"),
            ("Cannot connect to the Docker daemon at unix:///private", "Docker daemon 不可用"),
            ("docker: Error response from daemon: manifest unknown", "Docker 镜像不存在或不匹配"),
            ("docker: failed to resolve reference example@sha256:123: not found", "Docker 镜像不存在或不匹配"),
            ("docker: Error response from daemon: pull access denied", "Docker 镜像拉取失败"),
            ("docker: Error response from daemon: failed to create task for container: "
             "OCI runtime create failed: permission denied", "容器启动失败"),
            ("docker: Error response from daemon: permission denied", "未分类"),
            ('OCI runtime create failed: apparmor="DENIED" operation="mount"', "AppArmor 策略错误"),
            ("Unable to find image 'private' locally", "未分类"),
            ("docker: failed to pull: x509: certificate signed by unknown authority", "TLS 失败"),
            ("docker: failed to pull: lookup private: no such host", "DNS 解析失败"),
            ("urllib.error.HTTPError: HTTP Error 403: Forbidden", "HTTP 请求失败"),
            ("curl: (22) The requested URL returned error: 429", "请求限流"),
            ("write /private: no space left on device", "空间不足"),
            ("基线清单 SHA-256 不匹配", "校验失败"),
        ):
            with self.subTest(error):
                status, message = failed(stderr=error + "\n::error::secret", code=125)
                self.assertEqual(status, 125)
                self.assertEqual(message, f"种子步骤失败；阶段=生成系统基线；外层退出码=125；类别={category}")
        for code in (9999, True, "1\n::error::"):
            self.assertNotIn("退出码", failed(code=code)[1])
        self.assertEqual(failed(code=-9)[0], 137)

    def test_subprocess_boundary(self):
        # 外层使用真实 CLI 及管道；假命令仅执行临时目录内的本地输出，不执行仓库构建入口。
        code = r'''
import os, runpy, sys
ci = runpy.run_path(sys.argv[1])
scope = ci["main"].__globals__
scope["ROOT"] = os.getcwd()
def fake(stage):
    with ci["phase"](ci["GENERATE"]):
        os.write(2, b"::error::secret stderr\n")
        print("::add-mask::secret")
        return ci["command"]("/bin/bash", "-c", sys.argv[2])
scope["main"] = fake
sys.exit(ci["cli"](["seed_ci.py", "build"]))
'''
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp, prefix="seed-diag.") as cwd:
            for failure, expected, status in (
                (r"""printf 'START 1/3 检查断网容器挂载权限和源码\nSEED_PREFLIGHT_STEP=namespace\n'
                     printf 'unshare: cannot change root filesystem propagation: Permission denied\n' >&2
                     printf 'SEED_PREFLIGHT_EXIT=1\n' >&2; exit 1""",
                 "外层退出码=1；进度=1/3 权限预检；预检步骤=namespace；预检内部退出码=1"
                 "；命名空间分项=根挂载递归 private 传播设置；错误码=EACCES；类别=unshare 权限不足", 1),
                (r"""printf '\xff\n::warning::secret\nSTART 1/3 检查断网容器挂载权限和源码\n'
                     printf 'SEED_PREFLIGHT_STEP=namespace\n'
                     printf 'unshare: cannot change root filesystem propagation: Permission denied\n' >&2
                     printf '\xffSECRET ghp_private\nSEED_PREFLIGHT_EXIT=125\n' >&2; exit 17""",
                 "外层退出码=17；进度=1/3 权限预检；预检步骤=namespace；预检内部退出码=125；类别=unshare 权限不足", 17),
                (r"printf '\xffsecret'", "类别=输出解码失败", 1),
            ):
                result = subprocess.run([sys.executable, "-IB", "-c", code, CI.__file__, failure], cwd=cwd,
                                        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, capture_output=True)
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(result.stderr.decode(), f"种子步骤失败；阶段=生成系统基线；{expected}\n")

    def test_unknown_exception(self):
        secret_error = type("SECRET", (Exception,), {})
        for exc in (secret_error("::error::secret"), SystemExit("secret"), CI.StageFailure("secret"), CI.Refusal("secret")):
            with patch.object(CI, "main", side_effect=exc), patch("builtins.print") as emit:
                self.assertEqual(CI.cli(["seed_ci.py", "build"]), 1)
                self.assertEqual(emit.call_count, 1)
                self.assertNotIn("secret", emit.call_args.args[0].lower())


class SeedTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="seed-ci.")))
        self.enterContext(patch.object(CI, "WORK", self.work))
        self.env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REPOSITORY=CI.REPO,
                        GITHUB_REF=CI.REF, GITHUB_REF_PROTECTED="true", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_WORKFLOW_REF=f"{CI.REPO}/.github/workflows/seed.yml@{CI.REF}",
                        GITHUB_WORKFLOW_SHA=REV, GITHUB_SHA=REV, GITHUB_WORKSPACE=str(ROOT),
                        GITHUB_ACTOR="operator", GITHUB_RUN_ID="123", RUNNER_ENVIRONMENT="github-hosted",
                        RUNNER_OS="Linux", RUNNER_ARCH="X64", SEED_REVIEWED="true",
                        SEED_PUBLISH="false", SEED_INITIALIZE="false", SEED_DISTRO="debian-13",
                        GITHUB_OUTPUT=str(self.work / "outputs"), SEED_DEBIAN_PIN=json.dumps(PIN),
                        SEED_READ_TOKEN="ghp_readonly", SEED_API_TOKEN="api", SEED_PACKAGE_ID="123")
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def test_cli_stages(self):
        failure = subprocess.CalledProcessError(23, ["private"], stderr=b"::error::secret")
        build = dict(SEED_API_TOKEN="", SEED_READ_TOKEN="", SEED_BASELINE="cold")
        pre = [REV, ""]
        generated = pre + [f"BASELINE_SHA256={BASE}\n"]
        sums = self.work / "core/files/SHA256SUMS.txt"
        sums.parent.mkdir(parents=True)
        sums.write_text(f"{CORE}  files/debian13-agent.tar.gz\n")
        for step, stage, commands in (
            ("prepare", "Git 来源核对", [failure]),
            ("prepare", "Docker 与磁盘预检", pre + [failure]),
            ("build", "生成系统基线", pre + [failure]),
            ("build", "验基线", generated + [failure]),
            ("build", "Core 装配", generated + ["", failure]),
            ("build", "验 Core", generated + ["", ""]),
        ):
            oci = dict(recipe=lambda _: CORE, verify_core=Mock(side_effect=failure))
            with self.subTest(stage), patch.dict(os.environ, build if step == "build" else {}), \
                    patch.object(CI, "check_origin"), patch.object(CI, "command", side_effect=commands), \
                    patch.object(CI.os.path, "lexists", return_value=False), \
                    patch.object(runpy, "run_path", return_value=oci), patch("builtins.print") as emit:
                self.assertEqual(CI.cli(["seed_ci.py", step]), 23)
                self.assertEqual(emit.call_args.args, (f"种子步骤失败；阶段={stage}；外层退出码=23；类别=未分类",))

    def test_source(self):
        with patch.object(CI, "command", side_effect=[REV, ""]):
            self.assertEqual(CI.source("prepare"), ("debian-13", REV))
        for k, v in dict(GITHUB_REPOSITORY="fork/repo", GITHUB_REF="refs/heads/dev",
                         GITHUB_WORKFLOW_REF="other", GITHUB_WORKFLOW_SHA="0" * 40,
                         GITHUB_REF_PROTECTED="false", GITHUB_EVENT_NAME="pull_request",
                         GITHUB_RUN_ATTEMPT="2", SEED_REVIEWED="false", SEED_DISTRO="other",
                         SEED_WRITE_TOKEN="write", SEED_READ_TOKEN="").items():
            with self.subTest(k), patch.dict(os.environ, {k: v}), self.assertRaises(CI.Refusal):
                CI.source("prepare")
        for results in (["0" * 40], [REV, " M build.sh"]):
            with patch.object(CI, "command", side_effect=results), self.assertRaises(CI.Refusal):
                CI.source("prepare")
        with patch.dict(os.environ, SEED_WRITE_TOKEN="write", SEED_READ_TOKEN=""), self.assertRaises(CI.Refusal):
            CI.main("publish")

    def test_select(self):
        self.assertIsNone(CI.select("", "debian-13", PIN["recipe"], True))
        self.assertIsNone(CI.select(json.dumps(PIN), "debian-13", CORE, False))
        self.assertEqual(CI.select(json.dumps(PIN), "debian-13", PIN["recipe"], True), PIN)
        with self.assertRaises(ValueError):
            CI.select("", "debian-13", CORE, False)
        with self.assertRaises(CI.Refusal):
            CI.select(json.dumps(PIN), "ubuntu-24.04", CORE, True)
        for raw in (" ", "null", "[]", "{}", json.dumps(PIN)[:-1] + ', "recipe": "bad"}',
                    json.dumps(dict(PIN, extra=1)), *(json.dumps(dict(PIN, **{k: "X"})) for k in PIN)):
            with self.subTest(raw), self.assertRaises(ValueError):
                CI.select(raw, "debian-13", CORE, True)

    def test_origin(self):
        review = dict(state="approved", user=dict(type="User", login="other"),
                      environments=[dict(name="seed-publish")])
        for replies in ([BRANCH, ([], set())], [BRANCH, ([dict(review, user=dict(type="User", login="Operator"))], set())],
                        [BRANCH, ([dict(review, environments=[])], set())],
                        [(dict(BRANCH[0], protected=False), set())], [(dict(BRANCH[0], name="Main"), set())]):
            with patch.dict(os.environ, SEED_PUBLISH="true"), patch.object(CI, "api", side_effect=replies), \
                    self.assertRaises(CI.Refusal):
                CI.check_origin(REV)
        with patch.dict(os.environ, SEED_PUBLISH="true"), patch.object(CI, "api", side_effect=[BRANCH, ([review], set())]):
            CI.check_origin(REV)

    def test_permissions(self):
        writer = (dict(login="shiratori3"), {"write:packages", "read:packages"})
        reader = (writer[0], {"read:packages"})
        factory = Mock()
        factory.return_value.private.return_value = True
        factory.return_value.package_id = 123
        self.enterContext(patch.object(runpy, "run_path", return_value={"Registry": factory}))
        publishing = dict(SEED_PUBLISH="true", SEED_WRITE_TOKEN="ghp_write", SEED_PREPARED_ID="123")
        for mismatch in (dict(SEED_PREPARED_ID="456"), dict(SEED_PACKAGE_ID="0"), dict(SEED_WRITE_TOKEN="bad\n"),
                         dict(SEED_PACKAGE_ID="456", SEED_PREPARED_ID="456"), dict(SEED_PUBLISH="false")):
            with patch.dict(os.environ, publishing | mismatch), patch.object(CI, "api", return_value=writer), \
                    self.assertRaises(CI.Refusal):
                CI.authorization(True)
        factory.reset_mock()
        with patch.dict(os.environ, publishing), patch.object(CI, "api", return_value=writer):
            CI.authorization(True)
            factory.assert_called_once_with("shiratori3/wsl-agent-image-seeds", "shiratori3", "ghp_write",
                                            write=True, readonly_pat=False)
            self.assertNotIn("SEED_WRITE_TOKEN", os.environ)
        with patch.dict(os.environ, self.env), patch.object(CI, "api", return_value=reader):
            CI.authorization(False)
            factory.assert_called_with(CI.PACKAGE, "shiratori3", "ghp_readonly", write=False, readonly_pat=True)
        for write, scopes in ((False, {"write:packages", "repo"}), (False, {"read:packages", "repo"}),
                              (True, {"write:packages", "repo"}), (True, set()), (False, set())):
            env = publishing | dict(SEED_WRITE_TOKEN="gho_fixture", SEED_READ_TOKEN="github_pat_fixture")
            with patch.dict(os.environ, env), patch.object(CI, "api", return_value=(writer[0], scopes)):
                self.assertIs(CI.authorization(write), factory.return_value)
        with patch.dict(os.environ, publishing), patch.object(CI, "api", return_value=reader), self.assertRaises(CI.Refusal):
            CI.authorization(True)
        for reply in ((dict(login="other"), set()), (reader[0], {"repo", "delete:packages"})):
            with patch.dict(os.environ, self.env), patch.object(CI, "api", return_value=reply), self.assertRaises(CI.Refusal):
                CI.authorization(False)
        factory.return_value.private.return_value = False
        with patch.object(CI, "api", return_value=reader), self.assertRaises(CI.Refusal):
            CI.authorization(False)

    def test_api(self):
        connection = self.enterContext(patch.object(CI.http.client, "HTTPSConnection"))
        context = self.enterContext(patch.object(CI.ssl, "SSLContext"))
        response = MagicMock(status=200)
        connection.return_value.getresponse.return_value.__enter__.return_value = response
        headers = {}
        response.getheader.side_effect = headers.get
        response.read.return_value = b'{"login":"shiratori3"}'
        self.assertEqual(CI.api("/user", "fake")[0]["login"], "shiratori3")
        context.return_value.load_verify_locations.assert_called_once_with(cafile="/etc/ssl/certs/ca-certificates.crt")
        connection.assert_called_once_with("api.github.com", timeout=30, context=context.return_value)
        response.read.assert_called_once_with(CI.API_LIMIT + 1)
        for declared, expected in ((None, set()), (" ", set()), ("read:packages, repo", {"read:packages", "repo"})):
            if declared is not None:
                headers["X-OAuth-Scopes"] = declared
            self.assertEqual(CI.api("/user", "fake")[1], expected)
        for headers_case, body in [({}, b"{}" + b" " * CI.API_LIMIT), ({"Content-Length": "5"}, b"{}"),
                                   ({"Content-Length": "2000000"}, b"{}"), ({"Content-Encoding": "gzip"}, b"{}")]:
            headers.clear()
            headers.update(headers_case)
            response.read.return_value = body
            with self.assertRaises(CI.Refusal):
                CI.api("/user", "fake")

    def test_cold_trial(self):
        os.environ.update(SEED_DEBIAN_PIN="", SEED_INITIALIZE="true")
        del os.environ["SEED_READ_TOKEN"], os.environ["SEED_PACKAGE_ID"]
        for extra in (dict(SEED_PUBLISH="true"), dict(SEED_READ_TOKEN="ghp_readonly"), dict(SEED_DEBIAN_PIN=json.dumps(PIN))):
            with patch.dict(os.environ, extra), self.assertRaises(CI.Refusal):
                CI.source("prepare")
        with patch.object(CI, "command", side_effect=[REV, ""]), patch.object(CI, "preflight"), \
                patch.object(CI, "api", return_value=BRANCH) as api, patch.object(CI, "authorization") as auth:
            CI.main("prepare")
            api.assert_called_once_with(f"/repos/{CI.REPO}/branches/main", "api")
            auth.assert_not_called()
        self.assertEqual((self.work / "outputs").read_text(), "baseline=cold\n")

    def test_prepare_package_binding(self):
        for raw, publish, expected in (("", "true", "cold"), (json.dumps(PIN), "false", BASE),
                                       (json.dumps(dict(PIN, recipe=CORE)), "false", "cold")):
            registry = Mock(package_id=123)
            fetch = Mock()
            oci = dict(recipe=lambda _: PIN["recipe"], fetch_baseline=fetch)
            with patch.dict(os.environ, SEED_DEBIAN_PIN=raw, SEED_INITIALIZE="true", SEED_PUBLISH=publish), \
                    patch.object(CI, "command", side_effect=[REV, ""]), patch.object(CI, "preflight"), \
                    patch.object(CI, "check_origin"), patch.object(CI, "authorization", return_value=registry) as auth, \
                    patch.object(runpy, "run_path", return_value=oci):
                CI.main("prepare")
                auth.assert_called_once_with(False)
                self.assertEqual(fetch.called, expected == BASE)
                self.assertEqual((self.work / "outputs").read_text(), f"package_id=123\nbaseline={expected}\n")
                (self.work / "outputs").unlink()

    def test_fetch_no_fallback(self):
        fetch = Mock(side_effect=ValueError("不可用"))
        oci = dict(recipe=lambda _: PIN["recipe"], fetch_baseline=fetch)
        with patch.object(CI, "command", side_effect=[REV, ""]), patch.object(CI, "preflight"), patch.object(CI, "check_origin"), \
                patch.object(CI, "authorization", return_value="registry"), patch.object(runpy, "run_path", return_value=oci), \
                self.assertRaisesRegex(ValueError, "不可用"):
            CI.main("prepare")
        fetch.assert_called_once_with("registry", "debian-13", PIN["revision"], PIN["digest"], BASE,
                                      self.work / "baseline")
        self.assertFalse((self.work / "outputs").exists())

    def test_build_and_publish(self):
        real = runpy.run_path(str(ROOT / "lib/seed_oci.py"))
        for distro, (_, name) in CI.TARGETS.items():
            self.assertEqual(real["core_name"](distro), name)
            core = self.work / "core/files" / name
            core.parent.mkdir(parents=True, exist_ok=True)
            (core.parent / "SHA256SUMS.txt").write_text(f"{CORE}  files/{name}\n")
            baseline = self.work / "baseline"
            record = dict(PIN, revision=REV, distro=distro, core_sha=CORE)
            oci = dict(verify_core=Mock(), publish=Mock(return_value=record), recipe=lambda _: PIN["recipe"])
            os.environ.update(SEED_DISTRO=distro, SEED_READ_TOKEN="", SEED_WRITE_TOKEN="", SEED_API_TOKEN="",
                              SEED_BASELINE="cold" if distro == "debian-13" else BASE)
            with patch.object(CI, "command", side_effect=[REV, "", f"BASELINE_SHA256={BASE}\n", "", ""]) as cmd, \
                    patch.object(runpy, "run_path", return_value=oci):
                CI.main("build")
                self.assertEqual(cmd.call_count, 5 if distro == "debian-13" else 4)
                prefix = ("bash", "build.sh", "--distro", distro)
                self.assertEqual(cmd.call_args_list[-2].args, (*prefix, "--verify-baseline", baseline, "--baseline-sha256", BASE))
                cmd.assert_called_with(*prefix, "--profile", "core", "--baseline", baseline, "--baseline-sha256", BASE,
                                       "--reproduce", self.work / "core")
                oci["verify_core"].assert_called_once_with(distro, core, CORE)
            os.environ.update(SEED_BASELINE=BASE, SEED_CORE=CORE, SEED_PUBLISH="true", SEED_WRITE_TOKEN="write",
                              SEED_API_TOKEN="api")
            with patch.object(CI, "command", side_effect=[REV, ""]), patch.object(CI, "authorization", return_value="registry"), \
                    patch.object(CI, "check_origin"), \
                    patch.object(runpy, "run_path", return_value=oci):
                CI.main("publish")
            oci["publish"].assert_called_once_with("registry", distro, REV, baseline, BASE, core, CORE)

    def test_preflight_and_child_environment(self):
        with patch.object(CI.subprocess, "run") as child:
            CI.command("git", "status")
            self.assertEqual(set(child.call_args.kwargs["env"]), {"PATH", "LANG", "HOME"})
        with patch.object(CI, "ROOT", self.work), patch.object(CI, "command", return_value="linux/arm64"), \
                self.assertRaises(CI.Refusal):
            CI.preflight()
        with patch.object(CI, "ROOT", self.work), patch.object(CI, "command", return_value="linux/amd64"), \
                patch.object(CI.shutil, "disk_usage", return_value=Mock(free=1)), self.assertRaises(CI.Refusal):
            CI.preflight()
        with patch.object(CI, "ROOT", self.work), patch.object(CI, "WORK", self.work / ".tmp/seed-ci"), \
                patch.object(CI, "command", return_value="linux/amd64"), \
                patch.object(CI.shutil, "disk_usage", return_value=Mock(free=12 * 1024**3)):
            CI.preflight()
            self.assertEqual(CI.WORK.stat().st_mode & 0o777, 0o700)

    def test_workflow(self):
        text = (ROOT / ".github/workflows/seed.yml").read_text()
        self.assertIn("on:\n  workflow_dispatch:", text)
        self.assertIn("default: debian-13", text)
        self.assertEqual(text.count("default: false"), 3)
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", text)
        self.assertIn("github.workflow_sha == github.sha", text)
        self.assertIn("persist-credentials: false", text)
        self.assertRegex(text, r"uses: actions/checkout@[0-9a-f]{40} ")
        self.assertIn("inputs.publish && 'seed-publish' || 'seed-build'", text)
        self.assertNotRegex(text, r"artifact|cache@|packages:|: write|pull_request|push:|run:.*\$\{\{")
        prepare, later = text.split("run: python3 -IB lib/seed_ci.py prepare")
        build, publish = later.split("run: python3 -IB lib/seed_ci.py build")
        self.assertNotIn("SEED_WRITE_TOKEN", prepare + build)
        self.assertNotIn("secrets.", build)
        self.assertLess(prepare.index('[[ "$GITHUB_REF" == refs/heads/main'), prepare.index("uses: actions/checkout"))
        self.assertIn("(inputs.publish ||", prepare)
        self.assertIn("(inputs.distro == 'debian-13' && vars.SEED_DEBIAN_PIN != '')", prepare)
        self.assertIn("(inputs.distro == 'ubuntu-24.04' && vars.SEED_UBUNTU_PIN != '')", prepare)
        self.assertIn("&& secrets.SEED_READ_TOKEN || ''", prepare)
        self.assertEqual(text.count("SEED_PACKAGE_ID: ${{ vars.SEED_PACKAGE_ID }}"), 2)
        self.assertIn("SEED_PREPARED_ID: ${{ steps.prepare.outputs.package_id }}", publish)
        self.assertIn("success() && inputs.publish == true && inputs.reviewed == true", publish)
        self.assertIn("secrets.SEED_WRITE_TOKEN", publish)
