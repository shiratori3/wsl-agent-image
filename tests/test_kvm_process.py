"""仅用替身测试受保护来源、临时身份和 KVM API 访问，不调用真实提权或设备。"""

import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "lib" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


P, K, Q = load("native_probe"), load("kvm_process"), load("kvm_qemu")
NODE = Mock(st_uid=0, st_gid=108, st_mode=stat.S_IFCHR | 0o660, st_rdev=os.makedev(10, 232))
STATUS = "NoNewPrivs:\t1\nCapInh: 0\nCapPrm: 0\nCapEff: 0\nCapBnd: 0\nCapAmb: 0\n"


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, b"KVM_PROCESS_OK\n", b"")))
        self.node = self.enterContext(patch.object(os, "lstat", return_value=NODE))
        self.enterContext(patch.object(P.grp, "getgrnam", return_value=Mock(gr_gid=108)))
        self.enterContext(patch.object(P.grp, "getgrgid", return_value=Mock(gr_name="kvm")))
        self.enterContext(patch.object(P.pwd, "getpwuid", side_effect=KeyError))
        self.enterContext(patch.object(P.pwd, "getpwnam", side_effect=KeyError))

    def test_dispatch(self):
        rev = "e" * 40
        env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REPOSITORY=P.CI["REPO"],
                   GITHUB_REPOSITORY_ID="1515358422", GITHUB_REF=P.CI["REF"], GITHUB_REF_PROTECTED="true",
                   GITHUB_WORKFLOW_REF="shiratori3/wsl-agent-image/.github/workflows/native-probe.yml@refs/heads/main",
                   GITHUB_SHA=rev, GITHUB_WORKFLOW_SHA=rev, GITHUB_WORKSPACE=str(ROOT), GITHUB_RUN_ATTEMPT="1",
                   RUNNER_ENVIRONMENT="github-hosted", RUNNER_OS="Linux", RUNNER_ARCH="X64", PROBE_DEBIAN13="false",
                   PROBE_KVM="true", KVM_PROCESS="true", KVM_STAGE="api", PROBE_API_TOKEN="fixture", PROBE_REVIEWED="true")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(os, "geteuid", return_value=1001))
        self.enterContext(patch.object(P.sys, "argv", ["native_probe.py"]))
        self.enterContext(patch.object(os.path, "lexists", return_value=False))
        self.enterContext(patch.object(P.platform, "freedesktop_os_release",
                                       return_value={"ID": "ubuntu", "VERSION_ID": "24.04"}))
        self.enterContext(patch.object(P, "kvm_report", return_value="KVM_PROBE device=present"))
        out = self.enterContext(patch.object(P.sys, "stdout", io.StringIO()))
        self.enterContext(patch.object(P.sys, "stderr", io.StringIO()))
        git = Mock(side_effect=[rev, "", "verified"])
        api = Mock(return_value=({"name": "main", "protected": True, "commit": {"sha": rev}}, set()))
        self.enterContext(patch.dict(P.CI, command=git, api=api))
        for key, value in (("PROBE_KVM", "false"), ("PROBE_REVIEWED", "false"), ("KVM_PROCESS", "1"),
                           ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_RUN_ATTEMPT", "2")):
            with patch.dict(os.environ, {key: value}):
                self.assertEqual(P.main(), 1)
        git.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(P.main(), 0)
        self.assertIn("api=12 closed=1 child_rc=0", out.getvalue())
        api.assert_called_once()
        self.assertNotIn("PROBE_API_TOKEN", os.environ)
        self.assertEqual(git.call_args.args, ("git", "cat-file", "blob", rev + ":lib/kvm_process.py"))
        cmd = ("/usr/bin/sudo -n -- /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8 "
               "/usr/bin/setpriv --reuid=60001 --regid=kvm --clear-groups --no-new-privs "
               "--bounding-set=-all --inh-caps=-all --ambient-caps=-all "
               "/usr/bin/timeout --kill-after=2s 10s /usr/bin/python3 -IBS -")
        self.run.assert_called_once_with(tuple(cmd.split()), input=b"verified", cwd="/",
                                         env={"PATH": P.PATH, "LC_ALL": "C"}, close_fds=True,
                                         capture_output=True, timeout=20)

    def test_no_permission_changes_or_fallback(self):
        for node in (Mock(st_mode=stat.S_IFLNK), Mock(st_mode=NODE.st_mode, st_rdev=NODE.st_rdev, st_gid=0),
                     Mock(st_mode=stat.S_IFCHR | 0o666, st_rdev=NODE.st_rdev, st_uid=0, st_gid=108), NODE):
            self.node.return_value = node
            with patch.object(P.pwd, "getpwuid", return_value=object()):
                self.assertEqual(P.kvm_process(b"test")[1], 1)
        self.run.assert_not_called()
        for rc, out, err in ((0, b"secret", b""), (31, b"KVM_PROCESS_OK\n", b""),
                             (0, b"KVM_PROCESS_OK\n", b"secret"), (34, b"", b""), (1, b"", b"::error::secret")):
            self.run.return_value = subprocess.CompletedProcess([], rc, out, err)
            msg, result = P.kvm_process(b"test")
            self.assertEqual(result, 1)
            self.assertNotIn("secret", msg)
        self.assertEqual(self.run.call_count, 5)

    def test_live_stage_binding(self):
        for stage, reply, rc in (("baseline", "core", 1), ("core", "baseline", 1), ("core", "core", 0)):
            message = f"KVM_LIVE OK {reply} 92 {'a'*64}\n".encode()
            self.run.return_value = subprocess.CompletedProcess([], 0, None, message)
            self.assertEqual(P.kvm_process(b"test", qemu_dir="/fixture", output=Mock(), stage=stage)[1], rc)
            self.assertEqual(self.run.call_args.args[0][-1], stage)
        with self.assertRaises(ValueError):
            P.kvm_process(b"test", qemu_dir="/fixture", output=Mock(), stage="core-trial")

    def test_child(self):
        self.enterContext(patch.object(os, "getresuid", return_value=(60001,) * 3))
        self.enterContext(patch.object(os, "getresgid", return_value=(108,) * 3))
        self.enterContext(patch.object(os, "getgroups", return_value=[]))
        self.enterContext(patch.object(Path, "read_text", return_value=STATUS))
        opened = self.enterContext(patch.object(os, "open", return_value=5))
        self.enterContext(patch.object(os, "fstat", return_value=NODE))
        close = self.enterContext(patch.object(os, "close"))
        ioctl = self.enterContext(patch.object(K.fcntl, "ioctl", return_value=12))
        for change, code in ((patch.object(os, "getresuid", return_value=(0,) * 3), 31),
                             (patch.object(os, "getresgid", return_value=(0,) * 3), 31),
                             (patch.object(os, "getgroups", return_value=[1]), 31),
                             (patch.object(Path, "read_text", return_value=STATUS.replace("CapEff: 0", "CapEff: 1")), 32),
                             (patch.object(os, "lstat", return_value=Mock(st_mode=stat.S_IFREG)), 33)):
            with change:
                self.assertEqual(K.check(), code)
        opened.assert_not_called()
        self.assertEqual(K.check(), 0)
        opened.assert_called_once_with("/dev/kvm", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        ioctl.assert_called_once_with(5, 0xAE00)
        close.assert_called_once_with(5)
        ioctl.return_value = 13
        self.assertEqual(K.check(), 37)
        ioctl.side_effect = OSError
        self.assertEqual(K.check(), 36)
        self.assertEqual(close.call_count, 3)
        opened.side_effect = PermissionError
        self.assertEqual(K.check(), 34)
        self.run.assert_not_called()

    def test_paused_only(self):
        payload = [{"QMP": {"version": {"qemu": {"major": 8, "minor": 2, "micro": 2}}}},
                   {"id": "qmp_capabilities", "return": {}},
                   {"id": "query-kvm", "return": {"enabled": True, "present": True}},
                   {"id": "query-status", "return": {"running": False, "status": "prelaunch"}},
                   {"id": "quit", "return": {}}]
        for enabled, running, code in ((True, False, 0), (False, False, 42), (True, True, 42)):
            payload[2]["return"]["enabled"] = enabled
            payload[3]["return"]["running"] = running
            self.run.return_value.stdout = "\n".join(map(json.dumps, payload)).encode()
            self.assertEqual(K.paused_machine(), code)
        args, = self.run.call_args.args
        self.assertEqual(args[args.index("-accel") + 1], "kvm")
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertIn("-S", args)
        self.assertFalse(set(args) & {"-drive", "-netdev", "-kernel", "-fsdev", "-virtfs", "-daemonize"})
        self.assertEqual(set(self.run.call_args.kwargs["env"]), {"PATH", "LC_ALL", "LD_LIBRARY_PATH"})
        self.assertEqual([json.loads(line)["execute"] for line in self.run.call_args.kwargs["input"].splitlines()],
                         ["qmp_capabilities", "query-kvm", "query-status", "quit"])
        self.run.return_value.stderr = b"secret"
        self.assertEqual(K.paused_machine(), 40)
        self.run.return_value = subprocess.CompletedProcess([], 0, b"KVM_PROCESS_OK\n", b"")
        self.assertEqual(P.kvm_process(b"test", qemu_dir="/fixture")[1], 1)
        self.run.return_value.stdout = b"KVM_QEMU_OK\n"
        self.assertEqual(P.kvm_process(b"test", qemu_dir="/fixture")[1], 0)

    def test_no_system_qemu_before_verification(self):
        with patch.dict(os.environ, KVM_STAGE="qemu"), patch.object(P, "kvm_device", return_value="device=present"), \
                patch.object(Path, "read_text", side_effect=["flags : svm\n", "MemTotal: 32 kB\nMemAvailable: 16 kB\n"]):
            self.assertIn("qemu_x86_64=skipped", P.kvm_report())
        self.run.assert_not_called()


class PackageTests(unittest.TestCase):
    def test_download_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run, patch("builtins.print") as log:
            for index, (report, status) in enumerate(((b"403", "403"), (b"403\nsecret", "unknown"), (None, "unknown"))):
                run.side_effect = subprocess.CalledProcessError(22, ["secret"], stderr=report)
                with self.assertRaises(subprocess.CalledProcessError):
                    Q.fetch("https://fixture", Path(tmp) / str(index), 256)
                log.assert_called_with(f"KVM_QEMU fetch_rc=22 http={status}", flush=True)
                self.assertIn("%{stderr}%{response_code}", run.call_args.args[0])
                self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"})

    def test_refuse_before_extract(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "run") as run, \
                patch.object(Q, "packages", return_value={"qemu-system-x86": ("https://fixture", "0" * 64, "1")}), \
                patch.object(Q, "fetch", side_effect=lambda url, path, limit: path.write_bytes(b"untrusted")):
            with self.assertRaises(ValueError):
                Q.prepare(Path(tmp))
            run.assert_not_called()

    def test_refuse_before_index(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "run") as run, \
                patch.object(Q, "fetch", side_effect=lambda url, path, limit: path.write_bytes(b"untrusted")):
            with self.assertRaises(ValueError):
                Q.packages(Path(tmp))
            run.assert_not_called()

    def test_private_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Q, "ROOT", Path(tmp)), \
                patch.object(Q, "prepare", side_effect=ValueError), patch.object(os, "geteuid", return_value=1001):
            launch = Mock()
            with self.assertRaises(ValueError):
                Q.trial(b"test", launch)
            launch.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])
