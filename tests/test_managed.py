import contextlib
import hashlib
import importlib.util
import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
official_build = runpy.run_path(str(PROJECT / "lib/official_history.py"))["official_build"]
magpie_defaults = runpy.run_path(str(PROJECT / "assets/apps/provision.py"))["magpie_defaults"]
spec = importlib.util.spec_from_file_location("managed", PROJECT / "assets/setup/managed.py")
managed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(managed)


class Managed(unittest.TestCase):
    def setUp(self):
        temporary = PROJECT / ".tmp"
        temporary.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=temporary, prefix="managed-")))
        self.home = self.root / "agent"
        self.source = self.home / ".local/share/chezmoi"
        defaults = self.root / "defaults.json"
        self.bundle = self.root / "official.bundle"
        self.enterContext(patch.multiple(managed, HOME=self.home, SOURCE=self.source, DEFAULTS=defaults,
                                         OFFICIAL_BUNDLE=self.bundle))
        self.enterContext(patch.object(managed, "_initial", None))
        for method in ("getuid", "geteuid"):
            self.enterContext(patch.object(os, method, return_value=1000))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.confirm = self.enterContext(patch("builtins.input", return_value="yes"))
        self.paseo = self.home / managed.PASEO
        self.magpie = self.home / managed.MAGPIE_PLUGINS
        self.proxy = self.home / managed.PROXY
        digests = {}
        for relative, name in managed.TARGETS.items():
            data = b"factory\n"
            if relative == managed.PROXY:
                data = b'{"mode":"none"}\n'
            if relative == managed.PASEO:
                data = (PROJECT / "assets/apps/paseo.json").read_bytes()
            if relative == managed.MAGPIE_PLUGINS:
                data = magpie_defaults()
            digests[relative] = hashlib.sha256(data).hexdigest()
            for path in (self.home / relative, self.source / name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(0o600 if Path(name).name.startswith("private_") else 0o644)
        defaults.write_text(json.dumps(digests))
        self.official = {managed.TARGETS[key]: (self.source / managed.TARGETS[key]).read_bytes()
                         for key in managed.OFFICIAL_FILES}
        self.first = ("1" * 40, {name: b"old\n" for name in list(self.official)[:3]})
        self.bundle.write_bytes(official_build((self.first, ("2" * 40, self.official)), self.first[0]))

    def mock_cat(self):
        def cat(argv, cwd, env, **kwargs):
            self.assertEqual(argv[0], "/usr/local/bin/chezmoi")
            self.assertEqual(argv[-2], "cat")
            self.assertEqual(env["HOME"], str(cwd))
            relative = str(Path(argv[-1]).relative_to(cwd))
            source = Path(argv[argv.index("--source") + 1])
            item = source / managed.TARGETS[relative]
            self.assertEqual([p for p in source.rglob("*") if p.is_file()], [item])
            return subprocess.CompletedProcess(argv, 0, stdout=item.read_bytes())

        original = tempfile.TemporaryDirectory
        self.enterContext(patch.object(tempfile, "TemporaryDirectory",
                                       side_effect=lambda **kw: original(**dict(kw, dir=self.root))))
        return self.enterContext(patch.object(subprocess, "run", side_effect=cat))

    def test_only_agent_and_fixed_paths(self):
        with patch.object(os, "geteuid", return_value=0):
            for operation in (managed.show_diff, managed.restore, managed.snapshot):
                with self.assertRaises(PermissionError):
                    operation()
        for relative in ("../escape", ".zshrc", "/absolute"):
            with self.assertRaises(ValueError):
                managed.write_config(relative, b"{}")
        with self.assertRaises(ValueError):
            managed.write_config(managed.PROXY, b'{"mode":"none","secret":"credential"}')

    def test_restore_redacts_and_confirms_only_changes(self):
        cat = self.mock_cat()
        (self.source / "run_after_bad.sh").write_bytes(b"untrusted")
        (self.source / "dot_zshrc.tmpl").write_bytes(b"untrusted")
        personal = self.home / ".personal"
        personal.write_bytes(b"untouched")
        target = self.home / ".zshrc"
        target.write_bytes(b"private-change")
        self.proxy.unlink()
        for answer in ("", "n", "y", "YES", "Q"):
            self.confirm.return_value = answer
            managed.restore()
        text = self.output.getvalue()
        self.assertIn(f"当前本地来源：{self.source}", text)
        self.assertIn("覆盖无法自动撤销", text)
        self.assertEqual(text.count("已取消，未写入配置"), 5)
        self.assertNotIn("重新加载", text)
        cat.assert_not_called()
        self.assertEqual(target.read_bytes(), b"private-change")
        self.assertNotIn("private-change", self.output.getvalue())
        self.confirm.return_value = "yes"
        managed.restore()
        self.assertIn("已恢复 2 个受管文件。", self.output.getvalue())
        self.assertIn("未重启或重载服务。", self.output.getvalue())
        self.assertIn("请新开终端验证", self.output.getvalue())
        self.assertEqual(cat.call_count, 2)
        self.assertEqual(target.read_bytes(), b"factory\n")
        self.assertEqual(self.proxy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(personal.read_bytes(), b"untouched")

    def test_restore_no_diff_needs_no_confirmation_or_reload(self):
        managed.restore()
        self.confirm.assert_not_called()
        self.assertIn("受管配置与本地来源一致", self.output.getvalue())
        self.assertNotIn("重新加载", self.output.getvalue())
        self.assertNotIn("已恢复", self.output.getvalue())

    def test_restore_modules_only_reads_selected_and_retries(self):
        cat = self.mock_cat()
        names = (".zshrc", ".config/zsh/20.mise.sh")
        allowed = {path for key in names for path in (self.home / key, self.source / managed.TARGETS[key])}
        read = managed._read

        def checked(path, **kwargs):
            self.assertIn(path, allowed)
            return read(path, **kwargs)

        entry, module = (self.home / key for key in names)
        entry.write_bytes(b"legacy")
        module.unlink()
        self.confirm.side_effect = ["no", "yes"]
        with patch.object(managed, "_read", side_effect=checked):
            managed.restore(".zshrc", "20.mise.sh")
            self.assertEqual(entry.read_bytes(), b"legacy")
            self.assertFalse(module.exists())
            cat.assert_not_called()
            managed.restore(".zshrc", "20.mise.sh", ".zshrc")
            managed.restore("20.mise.sh")
        self.assertEqual(cat.call_count, 2)
        self.assertEqual(self.confirm.call_count, 2)
        self.assertIn("旧版 .zshrc", self.output.getvalue())
        self.assertIn("请新开终端验证", self.output.getvalue())
        self.assertNotIn("重载服务", self.output.getvalue())
        self.assertIn("所选文件与本地来源一致", self.output.getvalue())
        for path in (entry, module):
            self.assertEqual(path.read_bytes(), b"factory\n")

    def test_restore_publishes_fragments_before_entry_and_rolls_back_in_reverse(self):
        self.mock_cat()
        core = self.home / ".config/zsh/01.core.sh"
        login = self.home / ".config/zsh/85.login.sh"
        entry = self.home / ".zshrc"
        later = self.home / ".tmux.conf"
        core.unlink()
        login.write_bytes(b"custom")
        entry.write_bytes(b"legacy")
        later.write_bytes(b"later")
        replace = managed._replace
        writes = []

        def fail_after_entry(path, before, after):
            writes.append(path)
            if path == later:
                raise OSError("模拟后续配置发布失败")
            replace(path, before, after)

        with patch.object(managed, "_replace", side_effect=fail_after_entry), self.assertRaises(OSError):
            managed.restore()
        self.assertEqual(writes, [core, login, entry, later, entry, login, core])
        self.confirm.assert_called_once()
        self.assertFalse(core.exists())
        self.assertEqual(login.read_bytes(), b"custom")
        self.assertEqual(entry.read_bytes(), b"legacy")
        self.assertEqual(later.read_bytes(), b"later")

    def test_restore_group_excludes_user_files_and_theme_settings(self):
        self.mock_cat()
        for key in managed.ZSH_FILES:
            (self.home / key).write_bytes(b"changed")
        unrelated = (self.home / ".config/zsh/99.local.sh", self.home / ".p10k.zsh", self.proxy)
        for path in unrelated:
            path.unlink(missing_ok=True)
            path.symlink_to(self.root / "missing")
        managed.restore("zsh", ".zshenv")
        self.confirm.assert_called_once()
        self.assertNotIn("旧版 .zshrc", self.output.getvalue())
        self.assertEqual(len(managed.ZSH_FILES), 13)
        for key in managed.ZSH_FILES:
            self.assertEqual((self.home / key).read_bytes(), b"factory\n")
        for path in unrelated:
            self.assertTrue(path.is_symlink())

    def test_restore_invalid_modules_rejected_before_lock(self):
        with patch.object(managed, "_session", side_effect=AssertionError):
            for name in ("", "yes", "--force", "../.zshrc", ".config/zsh/01.core.sh", "99.local.sh",
                         "zshrc", ".p10k.zsh", "20.mise.sh ", "*", ".tmux.conf", "85.login.sh\n"):
                with self.assertRaises(ValueError):
                    managed.restore("zsh", name)
        self.confirm.assert_not_called()

    def test_restore_classifies_errors_without_offering_full_restore(self):
        with patch.object(managed, "_session", side_effect=AssertionError):
            for arg, reason in (("99.local.sh", "个人文件"), (".p10k.zsh", "该文件受管"),
                                (".tmux.conf", "该文件受管"), ("../.zshrc", "无效模块")):
                with self.assertRaisesRegex(ValueError, reason) as caught:
                    managed.restore("20.mise.sh", arg)
                self.assertNotIn("config restore", str(caught.exception))
        self.confirm.assert_not_called()

    def test_restore_feedback_matches_changed_files(self):
        self.mock_cat()
        for key, terminal, service in ((".tmux.conf", False, False), (".p10k.zsh", True, False),
                                       (".config/systemd/user/paseo.service", False, True)):
            (self.home / key).write_bytes(b"changed")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                managed.restore()
            text = out.getvalue()
            self.assertIn("全量恢复", text)
            self.assertIn("请取消", text)
            self.assertEqual("新开终端" in text, terminal)
            self.assertEqual("重载服务" in text, service)

    def test_restore_source_change_during_confirmation_is_atomic(self):
        self.mock_cat()
        keys = (".zshrc", ".config/zsh/85.login.sh")
        for key in keys:
            (self.home / key).write_bytes(b"personal")
        source = self.source / managed.TARGETS[keys[-1]]
        self.confirm.side_effect = lambda _: (source.write_bytes(b"updated"), "yes")[1]
        with self.assertRaisesRegex(RuntimeError, "来源已变动"):
            managed.restore(".zshrc", "85.login.sh")
        for key in keys:
            self.assertEqual((self.home / key).read_bytes(), b"personal")
        self.confirm.side_effect = None
        managed.restore(".zshrc", "85.login.sh")
        self.assertEqual((self.home / keys[-1]).read_bytes(), b"updated")

    def test_history_explains_current_source(self):
        (self.source / ".git").mkdir()
        with patch.object(managed, "_git", return_value=b"demo 2026-01-01\n"):
            managed.show_history()
        self.assertIn("不回退到这些提交", self.output.getvalue())
        self.assertIn("起点只含旧版官方模板，不是个人配置备份", self.output.getvalue())
        self.assertIn("不是 Windows 向导选项 5 显示的模板版本", self.output.getvalue())
        self.assertIn("demo 2026-01-01", self.output.getvalue())

    def test_history_disables_lazy_fetch_on_git_243(self):
        (self.source / ".git").mkdir()
        with patch.object(managed, "_run", side_effect=[b"refs/heads/stable\nrefs/heads/latest\n", b"", b""]) as run:
            managed.show_history()
        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            argv, _, env = call.args
            self.assertIn("--git-dir=.git", argv)
            self.assertNotIn("--no-lazy-fetch", argv)
            self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "file")

    def test_link_escape(self):
        cat = self.mock_cat()
        outside = self.root / "outside"
        outside.write_bytes(b"untouched")
        for path in (self.proxy, self.source / managed.TARGETS[managed.PROXY], self.proxy.parent):
            original = path.with_name("original")
            path.rename(original)
            path.symlink_to(outside)
            with self.assertRaises(OSError):
                managed.write_config(managed.PROXY, b'{"mode":"none"}')
            path.unlink()
            original.rename(path)
        self.proxy.unlink()
        os.link(outside, self.proxy)
        with self.assertRaises(ValueError):
            managed.restore()
        cat.assert_not_called()
        self.assertEqual(outside.read_bytes(), b"untouched")

    def test_paseo_auth_is_runtime_only(self):
        self.mock_cat()
        active = json.loads(self.paseo.read_bytes())
        auth = {"password": "runtime-hash", "another": "private"}
        active["daemon"]["auth"] = auth
        self.paseo.write_text(json.dumps(active))
        managed.show_diff()
        self.assertNotIn(managed.PASEO, self.output.getvalue())
        active["daemon"]["auth"] = {"password": "other-hash"}
        active["pluginsEnabled"] = False
        managed.write_config(managed.PASEO, json.dumps(active).encode())
        self.confirm.assert_not_called()
        source = self.source / managed.TARGETS[managed.PASEO]
        self.assertNotIn("auth", json.loads(source.read_bytes())["daemon"])
        current = json.loads(self.paseo.read_bytes())
        self.assertEqual(current["daemon"]["auth"], auth)
        current["custom"] = "target-secret"
        self.paseo.write_text(json.dumps(current))
        managed.restore()
        self.assertEqual(json.loads(self.paseo.read_bytes())["daemon"]["auth"], auth)
        self.assertNotIn("custom", json.loads(self.paseo.read_bytes()))
        self.assertNotIn("hash", self.output.getvalue())
        self.assertNotIn("target-secret", self.output.getvalue())

    def test_plugin_deltas_keep_sources_and_active_separate(self):
        self.mock_cat()
        self.assertEqual(managed.plugin_state(), (frozenset(), False))
        source = self.source / managed.TARGETS[managed.MAGPIE_PLUGINS]
        baseline = json.loads(source.read_bytes())
        baseline["plugins"][1].pop("off")
        source.write_text(json.dumps(baseline))
        magpie = json.loads(self.magpie.read_bytes())
        magpie["plugins"][0]["options"] = {"token": "active-secret"}
        magpie["plugins"].append({"spec": "/custom/qoder", "off": True})
        magpie["plugins"].reverse()
        self.magpie.write_text(json.dumps(magpie))
        paseo = json.loads(self.paseo.read_bytes())
        paseo["daemon"]["auth"] = {"password": "active-secret"}
        paseo["plugins"]["better-paseo"]["config"] = {"key": "active-secret"}
        paseo["plugins"]["custom"] = {"enabled": False}
        self.paseo.write_text(json.dumps(paseo))
        before = managed.plugin_state()
        with patch.object(managed, "_apply", side_effect=AssertionError):
            managed.write_plugins(before, *before)
        managed.write_plugins(before, {"qoder"}, True)
        self.assertEqual(managed.plugin_state(), (frozenset({"qoder"}), True))
        baseline["plugins"][0].pop("off")
        magpie["plugins"][-1].pop("off")
        paseo["plugins"]["better-paseo"]["enabled"] = True
        self.assertEqual(json.loads(source.read_bytes()), baseline)
        self.assertEqual(json.loads(self.magpie.read_bytes()), magpie)
        self.assertEqual(json.loads(self.paseo.read_bytes()), paseo)
        self.assertNotIn("active-secret", (self.source / managed.TARGETS[managed.PASEO]).read_text())
        with self.assertRaises(RuntimeError):
            managed.write_plugins(before, {"trae"}, False)
        managed.write_plugins(managed.plugin_state(), set(), False)
        self.assertEqual(managed.plugin_state(), before)
        self.assertIs(json.loads(self.magpie.read_bytes())["plugins"][-1]["off"], True)
        self.confirm.assert_not_called()

    def test_plugins_fail_closed_on_invalid_config(self):
        before = managed.plugin_state()
        for relative, substitutions in (
            (managed.MAGPIE_PLUGINS, [
                ('"off": true', '"off": 1'), ('"off": true', '"off": false, "off": true'),
                ('/qoder"', '/trae"'), ('/qoder"', '/./qoder"'), ('"autoUpdate": "off"', '"autoUpdate": true')]),
            (managed.PASEO, [
                ('"pluginsEnabled": true', '"pluginsEnabled": 1'), ('"directory"', '"npm"'),
                ('/better-paseo"', '/custom"'), ('"enabled": false', '"enabled": 0'),
                ('"enabled": false', '"enabled": true, "enabled": false')]),
        ):
            for path in (self.home / relative, self.source / managed.TARGETS[relative]):
                raw = path.read_text()
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    managed.write_plugins(before, {"qoder"}, True)
                self.assertFalse(path.exists())
                for old, new in substitutions:
                    with self.subTest(path=path, new=new):
                        path.write_text(raw.replace(old, new))
                        with self.assertRaises(ValueError):
                            managed.plugin_state()
                        with self.assertRaises(ValueError):
                            managed.write_plugins(before, {"qoder"}, True)
                path.write_text(raw)
        for selected, better in (({"unknown"}, True), ([], False), (set(), 1)):
            with self.assertRaises(ValueError):
                managed.write_plugins(before, selected, better)

    def test_plugin_global_switch_masks_enabled_entry(self):
        self.mock_cat()
        config = json.loads(self.paseo.read_bytes())
        config["pluginsEnabled"] = False
        config["plugins"]["better-paseo"]["enabled"] = True
        self.paseo.write_text(json.dumps(config))
        before = managed.plugin_state()
        self.assertIs(before[1], False)
        with self.assertRaisesRegex(ValueError, "全局"):
            managed.write_plugins(before, set(), True)
        self.assertEqual(json.loads(self.paseo.read_bytes()), config)

    def test_plugin_global_switch_and_transaction(self):
        self.mock_cat()
        before = managed.plugin_state()
        for path in (self.paseo, self.source / managed.TARGETS[managed.PASEO]):
            raw = path.read_text()
            path.write_text(raw.replace('"pluginsEnabled": true', '"pluginsEnabled": false'))
            with self.assertRaisesRegex(ValueError, "全局"):
                managed.write_plugins(before, {"trae"}, True)
            path.write_text(raw)
        paths = [path for key in (managed.MAGPIE_PLUGINS, managed.PASEO)
                 for path in (self.source / managed.TARGETS[key], self.home / key)]
        originals = {path: path.read_bytes() for path in paths}
        replace = managed._replace

        def race(path, old, new):
            if path == self.paseo:
                self.paseo.write_bytes(b'{"daemon":{"auth":"new-password"}}')
            replace(path, old, new)

        with patch.object(managed, "_replace", side_effect=race), self.assertRaises(RuntimeError):
            managed.write_plugins(before, {"trae"}, True)
        self.assertIn("new-password", self.paseo.read_text())
        for path in paths[:-1]:
            self.assertEqual(path.read_bytes(), originals[path])

    def test_snapshot_selected_plugins_and_providers(self):
        managed.snapshot()
        self.write_options()
        for path in (self.paseo, self.magpie):
            config = json.loads(path.read_bytes())
            config["custom"] = "not-for-git"
            path.write_text(json.dumps(config))
        with patch.object(managed, "_render", side_effect=lambda key, data: data):
            managed.write_plugins(managed.plugin_state(), frozenset(managed.PLUGIN_IDS), True)
        managed.snapshot_selected()
        for key in (managed.MAGPIE_PLUGINS, managed.PASEO):
            name = managed.TARGETS[key]
            raw = self.git("show", "HEAD:" + name)
            self.assertNotIn("not-for-git", raw)
            self.assertNotIn("runtime-secret", raw)
            config = json.loads(raw)
            if key == managed.PASEO:
                self.assertTrue(config["plugins"]["better-paseo"]["enabled"])
                self.assertIn("codex", config["agents"]["providers"])
                config["plugins"]["better-paseo"]["config"] = {"secret": True}
            else:
                self.assertTrue(all("off" not in item for item in config["plugins"]))
                config["plugins"][0]["options"] = {"secret": True}
            original = self.git("show", "HEAD^:" + name)
            self.assertFalse(managed._selected(key, original, json.dumps(config)))
            self.assertFalse(managed._selected(key, original, '{"plugins":"secret",' + raw[1:]))

    def test_write_cancel_and_rollback(self):
        self.mock_cat()
        source = self.source / managed.TARGETS[managed.PROXY]
        previous = source.read_bytes()
        self.proxy.write_bytes(b"custom")
        data = b'{"mode":"windows","port":7890}\n'
        self.confirm.return_value = "no"
        with self.assertRaises(RuntimeError):
            managed.write_config(managed.PROXY, data)
        self.assertEqual(source.read_bytes(), previous)
        self.confirm.return_value = "yes"
        replace = os.replace

        def fail_target(src, dst, **kwargs):
            if dst == self.proxy.name:
                raise OSError("模拟目标安装失败")
            replace(src, dst, **kwargs)

        with patch.object(os, "replace", side_effect=fail_target), self.assertRaises(OSError):
            managed.write_config(managed.PROXY, data)
        self.assertEqual(source.read_bytes(), previous)
        self.assertEqual(self.proxy.read_bytes(), b"custom")
        self.assertFalse(list(self.home.rglob(".managed-*")))
        managed.write_config(managed.PROXY, data)
        self.assertEqual(source.read_bytes(), data)
        self.assertEqual(self.proxy.read_bytes(), data)

    def test_new_password_during_confirmation_is_not_lost(self):
        self.mock_cat()
        source = self.source / managed.TARGETS[managed.PASEO]
        baseline = source.read_bytes()
        self.paseo.write_bytes(b'{"daemon":{},"custom":true}')
        changed = b'{"daemon":{"auth":{"password":"changed"}}}'
        self.confirm.side_effect = lambda _: (self.paseo.write_bytes(changed), "yes")[1]
        with self.assertRaises(RuntimeError):
            managed.write_config(managed.PASEO, b'{"daemon":{}}')
        self.assertEqual(self.paseo.read_bytes(), changed)
        self.assertEqual(source.read_bytes(), baseline)

    def git(self, *args):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=self.source, text=True,
                                       env={"HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                                            "GIT_CONFIG_GLOBAL": "/dev/null"}).strip()

    def test_snapshot_clean_stable_only_once(self):
        self.assertEqual(len(managed.TARGETS), 31)
        self.assertEqual(len(managed.OFFICIAL_FILES), 18)
        self.assertIn(".config/systemd/user/agentapps.slice", managed.TARGETS)
        self.assertNotIn(".config/debian13-agent/memory.json", managed.TARGETS)
        self.assertIn(".config/systemd/user/debian13-agent-opencode.service", managed.TARGETS)
        self.assertEqual(managed.TARGETS[".config/just/justfile"], "dot_config/just/justfile")
        (self.source / "run_before_test").write_bytes(b"untracked")
        self.paseo.write_bytes(b'{"daemon":{"auth":{"password":"runtime"}}}')
        managed.snapshot()
        self.bundle.unlink()
        (self.source / "dot_zshrc").write_bytes(b"later")
        with patch.object(managed, "_git", side_effect=AssertionError):
            managed.snapshot()

        git = self.git
        self.assertEqual(git("branch", "--show-current"), "stable")
        self.assertEqual(git("for-each-ref", "--format=%(refname)"), "refs/heads/latest\nrefs/heads/stable")
        self.assertEqual((self.source / ".git/refs/heads/latest").read_text(), git("rev-parse", "latest") + "\n")
        self.assertFalse((self.source / ".git/FETCH_HEAD").exists())
        self.assertEqual(git("rev-list", "--count", "latest"), "2")
        self.assertEqual(set(git("ls-tree", "-r", "--name-only", "latest").splitlines()), set(self.official))
        self.assertEqual(git("show", "latest^:dot_config/just/justfile"), "old")
        self.assertEqual(git("log", "--format=%an:%ae"), "Debian 13 Agent:agent@localhost")
        self.assertEqual(set(git("ls-tree", "-r", "--name-only", "HEAD").splitlines()),
                         set(managed.TARGETS.values()))
        self.assertEqual(git("show", "HEAD:dot_zshrc"), "factory")
        self.assertNotIn("runtime", git("show", "HEAD:" + managed.TARGETS[managed.PASEO]))
        self.assertEqual(git("remote"), "")
        managed.show_history()
        self.assertIn("来源 stable", self.output.getvalue())
        self.assertIn("官方模板 latest", self.output.getvalue())
        self.assertIn(git("rev-parse", "--short", "HEAD"), self.output.getvalue())
        self.assertNotIn("记录实例初始受管配置", self.output.getvalue())
        self.assertEqual(git("rev-list", "--count", "HEAD"), "1")

    def test_snapshot_real_templates_and_long_history(self):
        templates = runpy.run_path(str(PROJECT / "lib/team.py"))["templates"]()
        for key, data in templates.items():
            (self.source / managed.TARGETS[key]).write_bytes(data)
        managed.DEFAULTS.write_text(json.dumps({key: hashlib.sha256(data).hexdigest()
                                                for key, data in templates.items()}))
        current = {managed.TARGETS[key]: templates[key] for key in managed.OFFICIAL_FILES}
        old = {name: b"old" for name in list(current)[:5]}
        versions = (self.first, ("2" * 40, old), ("3" * 40, old), ("4" * 40, current))
        self.bundle.write_bytes(official_build(versions, "3" * 40))
        managed.snapshot()
        self.assertEqual(self.git("rev-list", "--count", "latest"), "4")
        self.assertEqual(self.git("rev-list", "--count", "stable"), "1")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "latest").splitlines(), sorted(current))
        self.git("fsck", "--strict")

    def test_snapshot_rejects_bad_official_history(self):
        changed = {**self.official, "dot_config/just/justfile": b"other\n"}
        for data, error in ((b"broken", RuntimeError), (official_build((self.first,)), ValueError),
                            (official_build((self.first, ("2" * 40, changed))), ValueError)):
            self.bundle.write_bytes(data)
            with self.assertRaises(error):
                managed.snapshot()
            self.assertFalse((self.source / ".git").exists())
            self.assertFalse(list(self.source.glob(".baseline-*")))
            self.assertIsNone(managed._initial)

    def test_snapshot_existing_main_untouched(self):
        self.git("init", "--template=", "--initial-branch=main")
        self.git("-c", "user.name=Legacy", "-c", "user.email=legacy@example.invalid",
                 "commit", "--allow-empty", "-m", "legacy")
        self.bundle.unlink()
        managed.snapshot()
        managed.show_history()
        self.assertIn("来源 main", self.output.getvalue())
        self.assertNotIn("官方模板 latest", self.output.getvalue())
        self.assertEqual(self.git("for-each-ref", "--format=%(refname)"), "refs/heads/main")

    def write_options(self, extra=False):
        with patch.object(managed, "_render", side_effect=lambda key, data: data):
            managed.write_config(managed.PROXY, b'{"mode":"windows","port":7890}')
            config = json.loads(self.paseo.read_bytes())
            config["daemon"]["auth"] = {"password": "runtime-secret"}
            config["agents"]["providers"].update({
                "codex": {"enabled": True, "command": ["/home/agent/.local/bin/codex"]},
                "antigravity": {"enabled": True, "command": ["/home/agent/.local/bin/agy", "acp"]},
            })
            if extra:
                config["agents"]["providers"]["codex"]["token"] = "not-for-git"
            managed.write_config(managed.PASEO, json.dumps(config).encode())

    def test_snapshot_selected_exact_and_once(self):
        self.addCleanup(os.umask, os.umask(0o002))
        managed.snapshot()
        latest = self.git("rev-parse", "latest")
        directory = self.source / ".git"
        packs = {p: p.read_bytes() for p in (directory / "objects/pack").glob("*")}
        self.assertEqual({p.suffix for p in packs}, {".pack", ".idx"})
        self.write_options()
        (self.source / ".gitattributes").write_text("* filter=untrusted\n")
        hook = self.source / ".git/hooks/pre-commit"
        hook.parent.mkdir(mode=0o755)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        managed.snapshot_selected()
        managed.snapshot_selected()
        self.assertEqual(self.git("branch", "--show-current"), "stable")
        self.assertEqual(self.git("rev-parse", "latest"), latest)
        self.assertEqual({p: p.read_bytes() for p in (directory / "objects/pack").glob("*")}, packs)
        for path in (directory, *directory.rglob("*")):
            self.assertFalse(path.stat().st_mode & 0o022, path)
            if path.is_file() and directory / "objects" in path.parents:
                self.assertFalse(path.stat().st_mode & 0o222, path)
        self.assertFalse(list(self.source.glob(".selected-*")))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "2")
        self.assertEqual(set(self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines()),
                         {managed.TARGETS[managed.PROXY], managed.TARGETS[managed.PASEO]})
        self.assertNotIn("runtime-secret", self.git("show", "HEAD:" + managed.TARGETS[managed.PASEO]))
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        self.git("fsck", "--strict")

    def test_snapshot_selected_respects_stable_lock(self):
        managed.snapshot()
        self.write_options()
        lock = self.source / ".git/refs/heads/stable.lock"
        lock.write_bytes(b"busy")
        with self.assertRaises(FileExistsError):
            managed.snapshot_selected()
        self.assertEqual(lock.read_bytes(), b"busy")
        self.assertFalse((self.source / ".git/index.lock").exists())
        self.assertEqual(self.git("rev-list", "--count", "stable"), "1")

    def test_snapshot_selected_unknown_paseo_only_skips_paseo(self):
        managed.snapshot()
        self.write_options(extra=True)
        managed.snapshot_selected()
        self.assertEqual(self.git("diff", "--name-only", "HEAD^", "HEAD"), managed.TARGETS[managed.PROXY])
        self.assertNotIn("not-for-git", self.git("show", "HEAD:" + managed.TARGETS[managed.PASEO]))

    def test_snapshot_selected_leaves_index_alone(self):
        managed.snapshot()
        self.write_options()
        (self.source / "extra").write_text("not-for-git")
        self.git("add", "--", "extra")
        managed.snapshot_selected()
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "extra")

    def test_snapshot_selected_rejects_different_process(self):
        managed.snapshot()
        self.write_options()
        with patch.object(os, "getpid", return_value=-1):
            managed.snapshot_selected()
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_snapshot_selected_rolls_back_failed_publication(self):
        managed.snapshot()
        self.write_options()
        replace = managed._replace

        def fail_branch(path, before, after):
            if path == self.source / ".git/refs/heads/stable":
                raise OSError("模拟分支发布失败")
            replace(path, before, after)

        with patch.object(managed, "_replace", side_effect=fail_branch), self.assertRaises(OSError):
            managed.snapshot_selected()
        self.assertFalse(list((self.source / ".git").rglob("*.lock")))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        self.assertEqual(self.git("fsck", "--strict"), "")

    def test_snapshot_selected_requires_clean_baseline(self):
        managed.snapshot()
        self.write_options()
        (self.source / "dot_zshrc").write_text("later")
        managed.snapshot_selected()
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_snapshot_selected_reverted_or_existing_repo(self):
        managed.snapshot()
        with patch.object(managed, "_render", side_effect=lambda key, data: data):
            managed.write_config(managed.PROXY, b'{"mode":"mihomo"}')
            managed.write_config(managed.PROXY, b'{"mode":"none"}')
        managed.snapshot_selected()
        managed.snapshot()
        self.write_options()
        managed.snapshot_selected()
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_snapshot_rejects_contamination_and_retries(self):
        item = self.source / "dot_zshrc"
        item.write_bytes(b"contaminated")
        with self.assertRaises(ValueError):
            managed.snapshot()
        item.write_bytes(b"factory\n")
        with patch.object(managed, "_run", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            managed.snapshot()
        self.assertFalse((self.source / ".git").exists())
        self.assertFalse(list(self.source.glob(".baseline-*")))
        managed.snapshot()
        self.assertTrue((self.source / ".git/HEAD").is_file())
