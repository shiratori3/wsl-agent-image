"""离线核对手动工作流的授权边界、复用与摘要交接。"""

import importlib.util
import json
import os
from pathlib import Path
import runpy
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
        for mismatch in (dict(SEED_PREPARED_ID="456"), dict(SEED_PACKAGE_ID="0"), dict(SEED_WRITE_TOKEN="ghs_write"),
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
        for reply in (writer, (dict(login="other"), reader[1]), (writer[0], {"read:packages", "repo"})):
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
