"""基线交接协议、只读输入和独立审核门禁的合成验证。不启动 QEMU。"""

import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
LIVE = runpy.run_path(str(ROOT / "lib/kvm_live.py"))
K = runpy.run_path(str(ROOT / "lib/kvm_process.py"))
P = runpy.run_path(str(ROOT / "lib/native_probe.py"))


class LiveTests(unittest.TestCase):
    def test_locked_inputs(self):
        # 使用真实系统锁、原件名和 URL，只将下载内容和期望摘要替换为合成字节。
        names = LIVE["INPUTS"]["inventory"]("baseline")
        inventory = {name: hashlib.sha256(name.encode()).hexdigest() for name in names}
        urls = {}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(LIVE["INPUTS"], inventory=lambda stage: inventory), \
                patch("builtins.print") as output:
            cache = Path(tmp)

            def fetch(url, dest, limit):
                name = dest.relative_to(cache).as_posix()
                urls[name] = url
                dest.write_bytes(name.encode())
                dest.chmod(0o600)

            LIVE["locked_inputs"](cache, fetch)
            self.assertEqual(urls.keys(), names.keys())
            self.assertEqual(len(set(urls.values())), len(names))
            self.assertTrue(all(url.startswith("https://") for url in urls.values()))
            output.assert_called_once_with(f"KVM_LIVE inputs={len(names)} bytes={sum(map(len, names))}", flush=True)
            inventory.pop("system/docker.asc")
            with self.assertRaises(ValueError):
                LIVE["locked_inputs"](cache, Mock(side_effect=AssertionError))

    def test_core_input_report(self):
        core = runpy.run_path(str(ROOT / "lib/kvm_core.py"))
        core["locked_inputs"] = Mock()
        git = {"prepare": Mock(return_value={}), "AUDIT": {"UPSTREAM": {}}}
        count = len(LIVE["INPUTS"]["inventory"]("core"))
        probe = Mock()
        with tempfile.TemporaryDirectory() as tmp, patch("runpy.run_path", side_effect=[git, core, {"prepare": probe}]), \
                patch("builtins.print") as output:
            LIVE["core_sources"](Path(tmp), None, {})
            core["locked_inputs"].assert_called_once_with(Path(tmp) / "core-cache", None)
            probe.assert_called_once_with(Path(tmp) / "browser", None)
            output.assert_any_call(f"KVM_CORE inputs={count} verified=1", flush=True)
            output.assert_called_with("KVM_CORE test_wheels=4 verified=1", flush=True)

    def test_shutdown(self):
        replies = [{"return": {}}, {"return": {"enabled": True, "present": True}},
                   {"event": "SHUTDOWN", "data": {"guest": True, "reason": "guest-shutdown"}}]
        ok = b"KVM_LIVE OK baseline 7 " + b"a" * 64 + b"\n"

        def result(messages, report=ok, rc=0, stage="baseline"):
            return K["live_result"](subprocess.CompletedProcess([], rc, b"\n".join(json.dumps(m).encode()
                                                                                   for m in messages), report), stage)

        self.assertEqual(result(replies), ok.decode().strip())
        self.assertEqual(result(replies, b"KVM_LIVE ERROR base\n"), "KVM_LIVE ERROR base")
        self.assertEqual(result(replies, b"KVM_LIVE ERROR browser_85\n", stage="core"), "KVM_LIVE ERROR browser_85")
        for suffix in (b"_90", b"_8", b"_85 private", b"_85\n::error::secret"):
            self.assertEqual(result(replies, b"KVM_LIVE ERROR browser" + suffix + b"\n", stage="core"),
                             "KVM_LIVE ERROR serial")
        core = ok.replace(b"baseline", b"core")
        self.assertEqual(result(replies, core, stage="core"), core.decode().strip())
        self.assertEqual(result(replies, stage="core"), "KVM_LIVE ERROR serial")
        with self.assertRaises(ValueError):
            result(replies, stage=".*")
        for raw in (b"", ok + ok, b"::error::secret\n", ok.replace(b"baseline", b"core")):
            self.assertEqual(result(replies, raw), "KVM_LIVE ERROR serial")
        self.assertEqual(result(replies, rc=1), "KVM_LIVE ERROR qemu_1_other_other")
        self.assertEqual(result([], b"::error::secret: /dev/fdset/1: Permission denied\n", 1),
                         "KVM_LIVE ERROR qemu_1_return_denied")
        self.assertEqual(result([], b"::error::secret: vgabios-stdvga.bin: No such file\n", -9),
                         "KVM_LIVE ERROR qemu_-9_vga_missing")
        for bad in (replies[:2], replies + replies[2:], replies + [{"error": "secret"}],
                    replies[:2] + [{"event": "SHUTDOWN", "data": {"guest": False, "reason": "host-signal"}}]):
            self.assertEqual(result(bad), "KVM_LIVE ERROR shutdown")

    def test_devices(self):
        args = K["live_command"](7)
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertEqual(args[args.index("-accel") + 1], "kvm")
        self.assertIn("fd=7,set=1", args)
        self.assertFalse(set(args) & {"-netdev", "-net", "-fsdev", "-virtfs", "-daemonize", "-vnc", "-spice"})
        drives = [args[i + 1] for i, item in enumerate(args) if item == "-drive"]
        self.assertEqual(len(drives), 2)
        self.assertTrue(all("format=raw" in d and "readonly=on" in d for d in drives))
        self.assertEqual([args[i + 1] for i, item in enumerate(args) if item == "-blockdev"], [
            "driver=file,node-name=retfile,filename=/dev/fdset/1,read-only=off,auto-read-only=off",
            "driver=raw,node-name=out,file=retfile,read-only=off,auto-read-only=off"])
        self.assertIn("virtio-blk-pci,drive=out,serial=pilot-return", args)
        self.assertIn("systemd.run=/mnt/pilot/guest.sh", K["CMDLINE"])
        self.assertIn("VGA,romfile=./tools/usr/share/seabios/vgabios-stdvga.bin", args)

    def test_output_limits_and_reaping(self):
        # 只运行本地合成字节生产器；超过任一上限时即使对方不退出也必须回收。
        with open(os.devnull, "rb") as stream:
            for fd, limit in ((1, 65536), (2, 4096)):
                cmd = ["/usr/bin/python3", "-IBS", "-c", f"import os;os.write({fd},b'x'*{limit})"]
                result = K["bounded_run"](cmd, stream, stream.fileno())
                self.assertEqual(result.returncode, 0)
                self.assertEqual(len(result.stdout + result.stderr), limit)
                cmd[-1] += f";import signal;os.write({fd},b'y');signal.pause()"
                with self.assertRaises(ValueError):
                    K["bounded_run"](cmd, stream, stream.fileno())

    def test_audit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(LIVE["audit"].__globals__, SIZE=32), \
                patch("subprocess.run") as child:
            work = Path(tmp)
            raw = work / "return.raw"
            raw.write_bytes(b"abc" + bytes(29))
            raw.chmod(0o600)
            digest = hashlib.sha256(b"abc").hexdigest()
            for size, sha in ((0, digest), (32, digest), (2, digest), (3, "b" * 64)):
                with self.assertRaises(ValueError):
                    LIVE["audit"](work, size, sha)
                (work / "candidate.tar.gz").unlink(missing_ok=True)
            child.assert_not_called()
            child.return_value.returncode = 0
            LIVE["audit"](work, 3, digest)
            self.assertEqual((work / "candidate.tar.gz").read_bytes(), b"abc")
            cmd = child.call_args.args[0]
            self.assertEqual(cmd[0], "/usr/bin/prlimit")
            self.assertIn("--as=3221225472", cmd)
            self.assertEqual(cmd[-4:], ("--audit", "debian-13", "baseline", digest))
            self.assertEqual(child.call_args.kwargs["stderr"], subprocess.DEVNULL)
            (work / "candidate.tar.gz").unlink()
            child.return_value.returncode = 1
            with self.assertRaises(ValueError):
                LIVE["audit"](work, 3, digest, "core", "ubuntu-24.04")
            self.assertEqual(child.call_args.args[0][-4:], ("--audit", "ubuntu-24.04", "core", digest))
            (work / "candidate.tar.gz").unlink()
            raw.write_bytes(b"abc" + bytes(28) + b"x")
            with self.assertRaises(ValueError):
                LIVE["audit"](work, 3, digest)
            self.assertEqual(child.call_count, 2)

    def test_serial_handoff(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            with self.subTest(distro=distro):
                self.serial_handoff(distro)

    def serial_handoff(self, distro):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            b = a / "second"
            b.mkdir()
            for d in (a, b):
                for leaf in (*LIVE["BOOT"], "input.raw"):
                    (d / leaf).write_bytes(b"iso")
                    (d / leaf).chmod(0o444)
            first = hashlib.sha256(b"baseline").hexdigest()
            events = []

            def launch(source, *, qemu_dir, output, stage):
                events.append(("launch", stage))
                self.assertEqual(qemu_dir, a if stage == "baseline" else b)
                self.assertEqual(output.read(), bytes(32))
                output.seek(0)
                output.write(stage.encode())
                digest = hashlib.sha256(stage.encode()).hexdigest()
                return f"KVM_LIVE OK {stage} {len(stage)} {digest}", 0

            def child(cmd, **kwargs):
                self.assertEqual(cmd[-3], distro)
                events.append(("audit", cmd[-2]))
                return subprocess.CompletedProcess(cmd, 0)

            def handoff(work, archive, digest, sources, product):
                self.assertEqual(product, distro)
                self.assertEqual((work, archive.read_bytes(), digest, sources), (a, b"baseline", first, "inputs"))
                self.assertEqual(archive.stat().st_mode & 0o777, 0o400)
                events.append(("handoff", "readonly"))
                return b

            with patch.dict(LIVE["baseline"].__globals__, capacity=Mock(), media=Mock(), SIZE=32,
                            core_sources=Mock(return_value="inputs"), handoff=handoff), \
                    patch.dict(LIVE["MATERIALS"], ISO_SHA256=hashlib.sha256(b"iso").hexdigest()), \
                    patch("subprocess.run", side_effect=child):
                self.assertEqual(LIVE["baseline"](a, None, b"source", launch, "a"*64, {}, distro=distro), 0)
            self.assertEqual(events, [("launch", "baseline"), ("audit", "baseline"), ("handoff", "readonly"),
                                      ("launch", "core"), ("audit", "core")])

    def test_audit_location_never_forwards_archive_data(self):
        filename = str(ROOT / "image.py")
        for message, expected in (("归档包含未清理的 private 内容", "_rule0"),
                                  ("缺少镜像必要配置", "_missing0"), ("::error::secret", "")):
            scope = {"EXCLUDES": ["private"], "msg": message}
            exec(compile("def verify_image():\n    pattern=EXCLUDES[0];configs={'unknown'};texts={}\n    raise ValueError(msg)",
                         filename, "exec"), scope)
            try:
                scope["verify_image"]()
            except ValueError as exc:
                self.assertEqual(LIVE["audit_location"](exc), "image_3" + expected)
            else:
                self.fail("未触发拒绝分支")

    def test_no_second_on_failure_or_baseline_only(self):
        for distro in ("ubuntu-24.04", "ubuntu", ""):
            with self.assertRaises(ValueError):
                LIVE["baseline"](None, None, None, None, "a"*64, distro=distro)
        handoff = Mock(side_effect=AssertionError)
        with patch.dict(LIVE["baseline"].__globals__, capacity=Mock(), media=Mock(), core_sources=Mock(),
                        run_vm=Mock(side_effect=ValueError), handoff=handoff):
            with self.assertRaises(ValueError):
                LIVE["baseline"](None, None, None, None, "a"*64, {})
        with patch.dict(LIVE["baseline"].__globals__, capacity=Mock(), media=Mock(), handoff=handoff,
                        core_sources=Mock(side_effect=AssertionError), run_vm=Mock(return_value=(None, None))):
            self.assertEqual(LIVE["baseline"](None, None, None, None, "a"*64), 0)
        handoff.assert_not_called()

    def test_gate(self):
        with patch.dict(os.environ, GITHUB_SHA="a" * 40), patch("subprocess.run", side_effect=AssertionError):
            for stage, sha in (("baseline", ""), ("baseline", "A" * 64), ("api", "a" * 64), ("core", "a" * 64),
                               ("core-trial", "a" * 64)):
                with patch.dict(os.environ, KVM_STAGE=stage, KVM_JOB_SHA=sha), self.assertRaises(ValueError):
                    P["approved_source"](kvm=True, process=True)
