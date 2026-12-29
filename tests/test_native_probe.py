"""只用替身验证手动来源、提权边界和脱敏协议，不启动任何外部命令。"""

import errno
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import subprocess
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("native_probe", ROOT / "lib/native_probe.py")
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)
REV = "a" * 40
SOURCE = (ROOT / P.INNER).read_bytes()
BRANCH = {"name": "main", "protected": True, "commit": {"sha": REV}}
OK = b"NATIVE_PROBE_OK\n"
EMPTY_DUMP_OK = b"NATIVE_PROBE_OK_IPV4_EMPTY_DUMP\n"


class NativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_REPOSITORY="shiratori3/wsl-agent-image", GITHUB_REPOSITORY_ID="1515358422",
                        GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                        GITHUB_WORKFLOW_REF="shiratori3/wsl-agent-image/.github/workflows/native-probe.yml@refs/heads/main",
                        GITHUB_SHA=REV, GITHUB_WORKFLOW_SHA=REV, GITHUB_WORKSPACE=str(ROOT),
                        GITHUB_REF_PROTECTED="true", GITHUB_RUN_ATTEMPT="1", RUNNER_OS="Linux",
                        RUNNER_ARCH="X64", RUNNER_ENVIRONMENT="github-hosted", PROBE_REVIEWED="true",
                        PROBE_DEBIAN13="true", PROBE_KVM="false", KVM_PROCESS="false", KVM_STAGE="api",
                        PROBE_API_TOKEN="fixture", HTTPS_PROXY="secret")
        self.git = Mock(side_effect=[REV, "", SOURCE.decode()])
        self.api = Mock(return_value=(BRANCH, set()))
        self.enterContext(patch.dict(P.CI, command=self.git, api=self.api))
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.object(P.sys, "argv", ["native_probe.py"]))
        self.enterContext(patch.object(os, "geteuid", return_value=1001))
        self.enterContext(patch.object(os.path, "lexists", return_value=False))
        self.enterContext(patch.object(P.platform, "freedesktop_os_release",
                                       return_value={"ID": "ubuntu", "VERSION_ID": "24.04"}))
        self.view = self.enterContext(patch.object(P, "mount_view", return_value=b"before"))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.run.return_value = subprocess.CompletedProcess([], 0, OK, b"")
        self.output = self.enterContext(patch.object(P.sys, "stdout", io.StringIO()))
        self.errors = self.enterContext(patch.object(P.sys, "stderr", io.StringIO()))

    def test_scope(self):
        text = (ROOT / ".github/workflows/native-probe.yml").read_text()
        self.assertIn("on:\n  workflow_dispatch:", text)
        self.assertEqual(text.count("default: false"), 4)
        self.assertIn("permissions:\n  contents: read\n", text)
        for item in ("github.ref_protected", "github.workflow_sha == github.sha", "github.run_attempt == '1'",
                     "inputs.probe_debian13 != inputs.probe_kvm && inputs.reviewed", "runs-on: ubuntu-24.04",
                     "PROBE_KVM: ${{ inputs.probe_kvm }}", "environment: seed-build",
                     "(!inputs.kvm_process || inputs.probe_kvm)", "KVM_PROCESS: ${{ inputs.kvm_process }}",
                     '[[ "$PROBE_DEBIAN13:$PROBE_KVM" == true:false || "$PROBE_DEBIAN13:$PROBE_KVM" == false:true ]]',
                     "persist-credentials: false", "ref: ${{ github.sha }}", "inputs.kvm_stage == 'qemu' && 10 || 3",
                     "concurrency: native-probe-debian-13",
                     "run: /usr/bin/python3 -IBS lib/native_probe.py"):
            self.assertIn(item, text)
        self.assertLess(text.index('[[ "$GITHUB_REF"'), text.index("uses: actions/checkout"))
        self.assertEqual(text.count("uses:"), 1)
        self.assertIn("actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683", text)
        self.assertNotRegex(text, r"secrets\.|artifact|cache@|packages:|: write|pull_request|push:|run:.*\$\{\{|sudo|docker")
        self.assertEqual(hashlib.sha256(SOURCE).hexdigest(), P.INNER_SHA256)

    def test_kvm_gate_before_queries(self):
        device = self.enterContext(patch.object(P, "kvm_device", side_effect=AssertionError))
        for native, kvm in (("true", "true"), ("false", "false"), ("false", "1"), ("true", "")):
            with patch.dict(os.environ, PROBE_DEBIAN13=native, PROBE_KVM=kvm):
                self.assertEqual(P.main(), 1)
        os.environ.update(PROBE_DEBIAN13="false", PROBE_KVM="true")
        for change in ({"PROBE_REVIEWED": "false"}, {"GITHUB_REF_PROTECTED": "false"},
                       {"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_WORKFLOW_SHA": "0" * 40}):
            with patch.dict(os.environ, change):
                self.assertEqual(P.main(), 1)
        with patch.object(os, "geteuid", return_value=0):
            self.assertEqual(P.main(), 1)
        self.git.assert_not_called()
        self.api.return_value = (dict(BRANCH, protected=False), set())
        self.assertEqual(P.main(), 1)
        self.assertEqual(self.git.call_count, 2)
        self.api.assert_called_once()
        device.assert_not_called()
        self.view.assert_not_called()
        self.run.assert_not_called()
        self.assertFalse(self.output.getvalue())

    def test_core_trial_requires_both_external_pins(self):
        os.environ.update(PROBE_DEBIAN13="false", PROBE_KVM="true", KVM_STAGE="core-trial", KVM_PROCESS="true",
                          KVM_JOB_SHA="c"*64, KVM_ZINIT_SHA="a"*64, KVM_P10K_SHA="b"*64)
        for change in ({"KVM_ZINIT_SHA": ""}, {"KVM_P10K_SHA": "B"*64}, {"KVM_STAGE": "baseline"},
                       {"KVM_JOB_SHA": ""}, {"KVM_STAGE": "core"}, {"KVM_PROCESS": "false"}):
            with patch.dict(os.environ, change):
                self.assertEqual(P.main(), 1)
        self.git.assert_not_called()
        trial = Mock(return_value=0)
        with patch.object(P, "kvm_report", return_value="test"), patch.object(P, "kvm_process", return_value=("ok", 0)), \
                patch.object(P.runpy, "run_path", return_value={"trial": trial}):
            self.assertEqual(P.main(), 0)
        self.assertEqual(trial.call_args.args[-2:], ("c"*64, {"zinit": "a"*64, "p10k": "b"*64}))
        self.assertEqual(trial.call_args.kwargs, {"distro": "debian-13"})
        self.assertEqual(set(os.environ), {"PATH", "LC_ALL"})

    def test_noble_trial_is_explicit_and_bound(self):
        os.environ.update(PROBE_DEBIAN13="false", PROBE_KVM="true", KVM_STAGE="noble-core-trial", KVM_PROCESS="true",
                          KVM_JOB_SHA="c"*64, KVM_ZINIT_SHA="a"*64, KVM_P10K_SHA="b"*64)
        for change in ({"KVM_STAGE": "noble"}, {"KVM_PROCESS": "false"}, {"KVM_STAGE": "noble-baseline"},
                       {"KVM_JOB_SHA": ""}, {"KVM_P10K_SHA": ""}, {"KVM_ZINIT_SHA": ""}, {"PROBE_REVIEWED": "false"}):
            with patch.dict(os.environ, change):
                self.assertEqual(P.main(), 1)
        self.git.assert_not_called()
        trial = Mock(return_value=0)
        with patch.object(P, "kvm_report", return_value="test"), patch.object(P, "kvm_process", return_value=("ok", 0)), \
                patch.object(P.runpy, "run_path", return_value={"trial": trial}):
            self.assertEqual(P.main(), 0)
        self.assertEqual(trial.call_args.kwargs, {"distro": "ubuntu-24.04"})
        self.assertEqual(trial.call_args.args[-2:], ("c"*64, {"zinit": "a"*64, "p10k": "b"*64}))
        self.assertEqual(set(os.environ), {"PATH", "LC_ALL"})

    def test_kvm_only(self):
        os.environ.update(PROBE_DEBIAN13="false", PROBE_KVM="true")
        info = Mock(st_mode=stat.S_IFCHR, st_rdev=os.makedev(10, 232))
        self.enterContext(patch.object(os, "lstat", return_value=info))
        access = self.enterContext(patch.object(os, "access", return_value=True))
        opened = self.enterContext(patch.object(os, "open", return_value=42))
        self.enterContext(patch.object(os, "fstat", return_value=info))
        ioctl = self.enterContext(patch.object(P.fcntl, "ioctl", return_value=12))
        closed = self.enterContext(patch.object(os, "close"))
        self.enterContext(patch.object(Path, "read_text", side_effect=[
            "model name: secret\nflags\t: vmx svm other\nflags\t: svm\n",
            "MemTotal:   16777216 kB\nMemAvailable:   13631488 kB\n",
        ]))
        self.enterContext(patch.object(os, "statvfs", return_value=Mock(f_bavail=1048576, f_frsize=4096)))
        self.enterContext(patch.object(os, "sched_getaffinity", return_value=set(range(4))))
        self.run.return_value = subprocess.CompletedProcess([], 0, b"QEMU emulator version 8.2.2 (secret)\n", b"")
        self.assertEqual(P.main(), 0)
        self.assertEqual(self.git.call_count, 2)
        self.api.assert_called_once_with("/repos/shiratori3/wsl-agent-image/branches/main", "fixture")
        self.assertNotIn("PROBE_API_TOKEN", os.environ)
        self.view.assert_not_called()
        access.assert_called_once_with("/dev/kvm", os.R_OK | os.W_OK, effective_ids=True, follow_symlinks=False)
        opened.assert_called_once_with("/dev/kvm", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        ioctl.assert_called_once_with(42, 0xAE00)
        closed.assert_called_once_with(42)
        self.run.assert_called_once_with(("/usr/bin/qemu-system-x86_64", "--version"), cwd="/",
                                         env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
                                         capture_output=True, timeout=5, close_fds=True)
        self.assertEqual(self.output.getvalue(),
                         "KVM_PROBE device=present rw_access=1 open_ro=ok api=12 vmx=0 svm=1 "
                         "qemu_x86_64=8.2.2 cpus=4 mem_total_MiB=16384 mem_available_MiB=13312 disk_available_MiB=4096\n")
        self.assertFalse(self.errors.getvalue())

    def test_kvm_missing_or_denied(self):
        info = Mock(st_mode=stat.S_IFCHR, st_rdev=os.makedev(10, 232))
        node = self.enterContext(patch.object(os, "lstat", side_effect=FileNotFoundError))
        self.enterContext(patch.object(os, "access", return_value=False))
        opened = self.enterContext(patch.object(os, "open", side_effect=PermissionError(errno.EACCES, "secret")))
        ioctl = self.enterContext(patch.object(P.fcntl, "ioctl", side_effect=PermissionError(errno.EPERM, "secret")))
        closed = self.enterContext(patch.object(os, "close"))
        self.assertEqual(P.kvm_device(), "device=absent")
        node.side_effect = None
        node.return_value = Mock(st_mode=stat.S_IFLNK)
        self.assertEqual(P.kvm_device(), "device=unexpected")
        opened.assert_not_called()
        node.return_value = info
        self.assertEqual(P.kvm_device(), "device=present rw_access=0 open_ro=EACCES")
        ioctl.assert_not_called()
        opened.side_effect = None
        opened.return_value = 42
        with patch.object(os, "fstat", return_value=info):
            self.assertEqual(P.kvm_device(), "device=present rw_access=0 open_ro=ok api=EPERM")
        closed.assert_called_once_with(42)
        self.run.side_effect = FileNotFoundError
        self.assertEqual(P.qemu_version(), "absent")
        self.run.side_effect = subprocess.TimeoutExpired("secret", 5)
        self.assertEqual(P.qemu_version(), "unknown")
        self.run.side_effect = None
        for out, err in ((b"::warning::secret", b""), (b"QEMU emulator version 7.2.1\n", b"secret")):
            self.run.return_value = subprocess.CompletedProcess([], 0, out, err)
            self.assertEqual(P.qemu_version(), "unknown")

    def test_launch(self):
        self.assertEqual(P.main(), 0)
        self.api.assert_called_once_with("/repos/shiratori3/wsl-agent-image/branches/main", "fixture")
        self.assertNotIn("PROBE_API_TOKEN", os.environ)
        self.assertEqual(self.git.call_args.args, ("git", "cat-file", "blob", REV + ":lib/native_probe_inner.py"))
        self.assertEqual(self.view.call_count, 2)
        expected = ("/usr/bin/sudo -n -- /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C "
                    "/usr/bin/setpriv --regid=0 --clear-groups --no-new-privs "
                    "--bounding-set=-all,+sys_admin,+mknod --inh-caps=-all --ambient-caps=-all "
                    "/usr/bin/timeout --kill-after=3s 20s /usr/bin/unshare --mount --propagation private "
                    "--pid --ipc --net --fork --kill-child --mount-proc -- /usr/bin/python3 -IBS -")
        self.run.assert_called_once_with(tuple(expected.split()), input=SOURCE, cwd="/",
                                         env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
                                         close_fds=True, capture_output=True, timeout=45)
        self.assertIn("未构建", self.output.getvalue())
        self.assertIn("旧根分离、路径套接字隔离、关闭继承描述符、独立写区、子进程回收与挂载清理",
                      self.output.getvalue())
        self.assertFalse(self.errors.getvalue())

    def test_isolation_failures_never_report_success(self):
        self.enterContext(patch.object(P, "approved_source", return_value=SOURCE))
        for code in range(52, 60):
            with self.subTest(code=code):
                self.run.return_value = subprocess.CompletedProcess([], code, b"", b"")
                self.assertEqual(P.probe(), P.FAILURES[code])
                for out, err in ((OK, b""), (EMPTY_DUMP_OK, b""), (b"", b"secret")):
                    self.run.return_value = subprocess.CompletedProcess([], code, out, err)
                    self.assertEqual(P.probe(), "启动、信号或结果协议异常")
        self.assertFalse(self.output.getvalue())
        self.assertFalse(self.errors.getvalue())

    def test_refuse_before_launch(self):
        for key, value in dict(GITHUB_EVENT_NAME="push", GITHUB_REPOSITORY="Shiratori3/wsl-agent-image",
                               GITHUB_REPOSITORY_ID="1", GITHUB_REF="refs/tags/main", GITHUB_REF_PROTECTED="false",
                               GITHUB_WORKFLOW_REF="seed.yml", GITHUB_WORKFLOW_SHA="b" * 40, GITHUB_SHA="bad",
                               GITHUB_WORKSPACE="/", GITHUB_RUN_ATTEMPT="2", RUNNER_ENVIRONMENT="self-hosted",
                               RUNNER_OS="Windows", RUNNER_ARCH="ARM64", PROBE_REVIEWED="false",
                               PROBE_DEBIAN13="false", KVM_PROCESS="true", KVM_STAGE="qemu",
                               SEED_PUBLISH="true", SEED_READ_TOKEN="secret").items():
            with self.subTest(key), patch.dict(os.environ, {key: value}):
                self.assertEqual(P.main(), 1)
        for change in (patch.object(os, "geteuid", return_value=0), patch.object(os.path, "lexists", return_value=True),
                       patch.object(P.sys, "argv", ["native_probe.py", "--build"]),
                       patch.object(P.platform, "freedesktop_os_release", return_value={"ID": "debian"})):
            with change:
                self.assertEqual(P.main(), 1)
        self.git.assert_not_called()
        for replies in (["b" * 40], [REV, "dirty"], [REV, "", "altered"]):
            self.git.side_effect = replies
            self.assertEqual(P.main(), 1)
        self.api.assert_not_called()
        for branch in (dict(BRANCH, protected=False), dict(BRANCH, name="fork"), dict(BRANCH, commit={"sha": "0" * 40})):
            with patch.dict(os.environ, self.env, clear=True):
                self.git.side_effect = [REV, "", SOURCE.decode()]
                self.api.return_value = (branch, set())
                self.assertEqual(P.main(), 1)
        self.run.assert_not_called()
        self.assertNotIn("secret", self.errors.getvalue())

    def test_fail_closed(self):
        self.enterContext(patch.object(P, "approved_source", return_value=SOURCE))
        for code in (*P.FAILURES, 0, 1, -9, 255):
            self.run.return_value = subprocess.CompletedProcess([], code, b"", b"")
            self.assertEqual(P.main(), 1)
        for code, out, err in ((0, OK, b"secret"), (0, OK * 2, b""), (1, OK, b""), (1, b"", b"::error::secret"),
                               (0, OK + b"\xff::warning::secret", b""), (1, b"", b"unshare: unshare failed: secret\n")):
            self.run.return_value = subprocess.CompletedProcess([], code, out, err)
            self.assertEqual(P.main(), 1)
        self.run.return_value = subprocess.CompletedProcess(
            [], 1, b"", b"unshare: cannot change root filesystem propagation: Permission denied\n")
        self.assertEqual(P.main(), 1)
        self.assertIn("EACCES", self.errors.getvalue())
        self.run.return_value = subprocess.CompletedProcess(
            [], 1, b"", b"unshare: mount /proc failed: Operation not permitted\n")
        self.assertEqual(P.probe(), "独立 proc 初始化（EPERM）")
        self.run.return_value = subprocess.CompletedProcess([], 0, OK, b"")
        self.view.side_effect = [b"before", b"secret"]
        self.assertEqual(P.main(), 1)
        self.assertIn("父挂载视图变化", self.errors.getvalue())
        self.view.side_effect = None
        for failure in (subprocess.TimeoutExpired("secret", 45), RuntimeError("::error::secret")):
            self.run.side_effect = failure
            self.assertEqual(P.main(), 1)
        self.assertNotRegex(self.errors.getvalue(), "secret|::|Traceback|unshare:")
        self.assertFalse(self.output.getvalue())

    def test_timeout_cannot_confirm_cleanup(self):
        self.enterContext(patch.object(P, "approved_source", return_value=SOURCE))
        self.run.side_effect = subprocess.TimeoutExpired("secret", 45)
        self.view.side_effect = [b"before", b"before", b"before", b"after"]
        self.assertEqual(P.probe(), "外层超时，无法确认清理")
        self.assertEqual(P.probe(), "外层超时，父挂载视图变化")

    def test_network_codes_require_clean_streams_and_unchanged_parent(self):
        self.enterContext(patch.object(P, "approved_source", return_value=SOURCE))
        self.assertEqual(set(P.NETWORK_FAILURES), {41, *range(60, 77), 78, 79, 80, 83, 86, 90, 91, 95})
        self.assertTrue(P.NETWORK_FAILURES.keys().isdisjoint(P.FAILURES))
        for code, label in P.NETWORK_FAILURES.items():
            with self.subTest(code=code):
                self.run.return_value = subprocess.CompletedProcess([], code, b"", b"")
                self.assertEqual(P.probe(), f"断网检查（{code}）：{label}；父挂载视图未变")
                self.assertEqual(P.main(), 1)
        for code, out, err in ((61, OK, b""), (69, b"", b"::error::secret"), (71, b"\xffsecret", b""),
                               (77, b"", b""), (-9, b"", b"")):
            self.run.return_value = subprocess.CompletedProcess([], code, out, err)
            self.assertEqual(P.probe(), "启动、信号或结果协议异常")
        self.run.return_value = subprocess.CompletedProcess([], 65, b"", b"")
        self.view.side_effect = [b"before", b"after"]
        self.assertEqual(P.probe(), "父挂载视图变化")
        self.assertFalse(self.output.getvalue())
        self.assertNotRegex(self.errors.getvalue(), r"secret|::|Traceback|/proc|/sys|[0-9]+\.[0-9]+\.")

    def test_verified_empty_dump_requires_single_clean_handshake(self):
        self.enterContext(patch.object(P, "approved_source", return_value=SOURCE))
        for code, out, err in ((0, EMPTY_DUMP_OK + OK, b""), (0, EMPTY_DUMP_OK * 2, b""),
                               (0, EMPTY_DUMP_OK[:-1], b""), (0, EMPTY_DUMP_OK, b"secret"),
                               (76, EMPTY_DUMP_OK, b""), (50, EMPTY_DUMP_OK, b""), (0, b"", b"")):
            self.run.return_value = subprocess.CompletedProcess([], code, out, err)
            self.assertEqual(P.main(), 1)
        self.run.return_value = subprocess.CompletedProcess([], 0, EMPTY_DUMP_OK, b"")
        self.view.side_effect = [b"before", b"after", b"before", b"before"]
        self.assertEqual(P.main(), 1)
        self.assertFalse(self.output.getvalue())
        self.assertEqual(P.main(), 0)
        self.assertIn("本地内核全表查询确认零条记录", self.output.getvalue())
        self.assertNotIn("secret", self.errors.getvalue())
