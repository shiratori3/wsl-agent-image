"""只使用合成制品和命令替身；不读取真实账号或启动服务。"""

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, call, patch


PROJECT = Path(__file__).resolve().parents[1]
DISTROS = ("debian-13", "ubuntu-24.04")


def team(distro, profile, root=PROJECT):
    return runpy.run_path(str(root / "lib/team.py"), init_globals={"DISTRO": distro, "PROFILE": profile})


def module(items, name):
    result = ModuleType(name)
    exec(compile(items[name][0], name, "exec"), vars(result))
    return result


class LeanRuntime(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="lean-runtime.")))
        self.out = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))

    def test_contents_and_entrypoints(self):
        for distro in DISTROS:
            for profile in ("core", "agent"):
                with self.subTest(distro=distro, profile=profile):
                    t = team(distro, profile)
                    slug = t["SLUG"]
                    items = t["payload"]()
                    self.assertFalse(t["SKILLS"] or t["skill_links"]() or t["skill_payload"](self.root))
                    self.assertFalse(any(name.startswith(t["SOURCE"]) for name in items))
                    recipes = items[f"usr/local/share/{slug}/instance.just"]
                    self.assertEqual(recipes[:2], items[t["HOME"] + ".config/just/justfile"][:2])
                    self.assertEqual(recipes[2], 0)
                    for path in (f"sbin/{slug}-init", f"bin/{slug}-terminal"):
                        data, mode, owner = items["usr/local/" + path]
                        self.assertEqual((mode, owner), (0o755, 0))
                        self.assertIn(f"{slug}-v1-{profile}\\n".encode(), data)
                    for name, (data, _, _) in items.items():
                        raw = name.encode() + data.lower()
                        self.assertNotRegex(raw, rb"magpie|paseo|mihomo|official\.bundle|clash|agentapps|/mcp")
                        if profile == "core":
                            self.assertNotRegex(raw, rb"opencode|codex|\brtk\b")
                        if distro == DISTROS[1]:
                            self.assertNotIn(b"debian13-agent", raw)
                        if name.endswith((".sh", ".zshrc")) and shutil.which("zsh"):
                            subprocess.run(["zsh", "-fn"], input=data, check=True, cwd=self.root,
                                           env={"HOME": str(self.root), "PATH": "/usr/bin:/bin"})
                    help_text = subprocess.check_output(["/usr/bin/python3", "-I", "-"],
                                                        input=items[f"usr/local/bin/{slug}-help"][0])
                    self.assertIn(b"just -g list", help_text)
                    self.assertEqual(b"just -g setup codex" in help_text, profile == "agent")
        with self.assertRaises(ValueError):
            team(DISTROS[0], "unknown")

    def test_ubuntu_stage_matches_source_and_rejects_base_drift(self):
        root = self.root / ".debian13-agent-build.lean/rootfs/tmp/debian13-agent-build"
        (root / "lib").mkdir(parents=True)
        for name in ("team.py", "profiles.py", "targets.py"):
            shutil.copyfile(PROJECT / "lib" / name, root / "lib" / name)
        shutil.copyfile(PROJECT / "components.lock.json", root / "components.lock.json")
        for name in ("base", "lean"):
            shutil.copytree(PROJECT / "assets" / name, root / "assets" / name)
        apps = root / "assets/apps"
        apps.mkdir()
        for name in ("mise.toml", "uv.toml", "pip.conf", "npmrc", "bunfig.toml", "provision.py",
                     "dsh", "paseo-password", "paseo.service", "magpie-windows-web.service", "magpie-plugins.lock.json"):
            shutil.copyfile(PROJECT / "assets/apps" / name, apps / name)
        (root / "base.sh").touch()
        runpy.run_path(str(root / "lib/targets.py"))["stage"](root)
        for profile in ("agent", "core"):
            staged = team(DISTROS[1], profile, root)
            items = staged["payload"]()
            self.assertEqual(items, team(DISTROS[1], profile)["payload"]())
            name = "home/agent/.zshrc"
            target = self.root / "zshrc"
            shutil.copyfile(root / "assets/base/zshrc", target)
            staged["replace_base_template"](name, target, items[name][0])
            self.assertEqual(target.read_bytes(), items[name][0])
            target.write_text("unexpected")
            with self.assertRaises(ValueError):
                staged["replace_base_template"](name, target, items[name][0])

    def test_installation_and_offline_tool(self):
        lock = json.loads((PROJECT / "components.lock.json").read_bytes())
        inputs = self.root / "inputs"
        (inputs / "licenses").mkdir(parents=True)
        for name in ("codex", "chezmoi"):
            package = lock["packages"][name]
            for leaf, spec in [(name, package), *(("licenses/" + k, v) for k, v in package["licenses"].items())]:
                data = b"\x7fELF" + leaf.encode()
                (inputs / leaf).write_bytes(data)
                spec["sha256"] = hashlib.sha256(data).hexdigest()
        path = self.root / "components.lock.json"
        path.write_text(json.dumps(lock))
        for distro in DISTROS:
            for profile in ("agent", "core"):
                t = team(distro, profile)
                t["installation"].__globals__["LOCK"] = path
                items = t["installation"](inputs)
                self.assertEqual(items[t["CHEZ"]], (b"\x7fELFchezmoi", 0o755, 0))
                self.assertEqual(len(t["optional_hashes"]()), 3 if profile == "agent" else 0)
                if profile == "core":
                    continue
                tool = module(items, t["LIB"] + "codex.py")
                tool.BIN = self.root / distro
                tool.BIN.mkdir()
                tool.SOURCE = inputs / "codex"
                with patch("os.getuid", return_value=1000), patch("os.geteuid", return_value=1000):
                    tool.install()
                    with self.assertRaises(FileExistsError):
                        tool.install()
                    tool.SOURCE.write_bytes(b"\x7fELFbad")
                    with self.assertRaises(ValueError):
                        tool.install()
                    with self.assertRaises(ValueError):
                        t["installation"](inputs)
                    self.assertEqual((tool.BIN / "codex").read_bytes(), b"\x7fELFcodex")
                    tool.SOURCE.write_bytes(b"\x7fELFcodex")

    def test_background_marker_and_manager(self):
        for distro in DISTROS:
            for profile in ("agent", "core"):
                t = team(distro, profile)
                items = t["payload"]()
                slug = t["SLUG"]
                terminal = module(items, f"usr/local/bin/{slug}-terminal")
                terminal.READY = self.root / "absent"
                terminal.MARKER = self.root / "marker"
                terminal.MARKER.write_text(f"{slug}-v1\n")
                terminal.start = MagicMock()
                with patch.dict(os.environ, {}, clear=True), patch("os.getuid", return_value=0), \
                        patch("os.geteuid", return_value=0), patch.object(terminal, "foreground") as fg:
                    terminal.main()
                    fg.assert_not_called()
                    os.environ["WSL_DISTRO_NAME"] = "test"
                    fg.return_value = False
                    terminal.main()
                    fg.return_value = True
                    with self.assertRaises(RuntimeError):
                        terminal.main()
                    terminal.start.assert_not_called()
                init = module(items, f"usr/local/sbin/{slug}-init")
                with patch.object(subprocess, "run") as run, patch.object(Path, "is_socket", return_value=True):
                    init.finish_setup()
                    self.assertEqual([c.args[0] for c in run.call_args_list],
                                     [["/usr/bin/systemctl", "--no-ask-password", "start", "user@1000.service"]])
                init.READY = self.root / "ready"
                init.groups = MagicMock(side_effect=[[], ["sudo"], []])
                init.verify_sudo = MagicMock(side_effect=RuntimeError("unsafe"))
                init.run = MagicMock()
                with self.assertRaises(RuntimeError):
                    init.authorize()
                self.assertEqual(init.run.call_args_list, [call("/usr/sbin/usermod", "-aG", "sudo", "agent"),
                                                            call("/usr/bin/gpasswd", "-d", "agent", "sudo")])
                self.assertFalse(init.READY.exists())

    def test_password_order_and_marker_lock(self):
        for distro in DISTROS:
            t = team(distro, "core")
            slug = t["SLUG"]
            init = module(t["payload"](), f"usr/local/sbin/{slug}-init")
            init.MARKER = self.root / f"{slug}-image"
            init.MARKER.write_text(f"{slug}-v1-core\n")
            init.MARKER.chmod(0o644)
            init.READY = self.root / f"{slug}-ready"
            init.SUDOERS = self.root / "sudoers"
            init.SUDOERS.write_text("%sudo ALL=(ALL:ALL) ALL\n")
            (self.root / "sudoers.d").mkdir(exist_ok=True)
            init.os = MagicMock(wraps=os, O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK)
            init.os.getuid.return_value = init.os.geteuid.return_value = 0
            init.os.isatty.return_value = True
            init.os.chdir.return_value = init.os.umask.return_value = None
            init.os.fstat.return_value = SimpleNamespace(st_uid=0, st_mode=init.MARKER.stat().st_mode)
            init.groups = MagicMock(return_value=[])
            init.run = MagicMock()
            actions = MagicMock()
            init.ensure_password = actions.ensure_password
            init.authorize = actions.authorize
            init.start_manager = actions.start_manager
            with patch("sys.argv", ["init"]):
                with init.MARKER.open("rb") as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX)
                    with self.assertRaises(BlockingIOError):
                        init.main()
                self.assertEqual(actions.mock_calls, [])
                init.main()
                self.assertEqual(actions.mock_calls, [
                    call.ensure_password("root", 1, "系统管理员"), call.ensure_password("agent", 2, "日常开发账号"),
                    call.authorize(), call.start_manager()])
                actions.reset_mock()
                init.groups.return_value = ["docker"]
                with self.assertRaises(RuntimeError):
                    init.main()
                self.assertEqual(actions.mock_calls, [])

    def test_setup_lock_skip_and_proxy(self):
        t = team(DISTROS[0], "core")
        items = t["payload"]()
        setup = module(items, "usr/local/bin/debian13-agent-setup")
        proxy = module(items, t["LIB"] + "proxy.py")
        setup.STATE = self.root
        proxy.PORT = self.root / "windows-port"
        with patch("os.getuid", return_value=1000), patch("os.geteuid", return_value=1000), \
                patch("os.umask"), patch("os.isatty", return_value=True), \
                patch("os.tcgetpgrp", return_value=os.getpgrp()), patch("builtins.input", return_value="") as ask:
            fd = os.open(self.root, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    setup.main(["--first"])
            finally:
                os.close(fd)
            setup.main(["--first"])
            setup.main(["--first"])
            ask.assert_called_once()
            for args in (["windows", "65536"], ["windows", "user:password@host"], ["codex"]):
                with self.assertRaises(ValueError):
                    setup.main(args)
            self.assertFalse(proxy.PORT.exists())
            setup.main(["windows", "7890"])
            with patch.dict(os.environ, {}, clear=True), patch.object(subprocess, "run") as run:
                run.return_value = SimpleNamespace(stdout=b'[{"gateway":"192.0.2.1"}]')
                proxy.main(["mode"])
                run.assert_not_called()
                proxy.main(["shell", "windows"])
                self.assertIn("http://192.0.2.1:7890", self.out.getvalue())
                os.environ["HTTP_PROXY"] = ""
                proxy.main(["shell", "windows"])
                run.assert_called_once()
                setup.main(["none"])
                self.assertEqual(proxy.PORT.read_text(), "0\n")
