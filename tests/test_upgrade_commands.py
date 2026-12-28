"""只在本轮临时树中执行真实文件交换；身份查询、改属主和 just 用替身。"""

from contextlib import redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("upgrade_commands", PROJECT / "lib/upgrade_commands.py")
upgrade = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(upgrade)
USER = upgrade.HOME + "/.config/just/justfile"
SOURCE = upgrade.SOURCE + "/dot_config/just/justfile"
ROUTER = "usr/local/lib/debian13-agent/instance_commands.py"
HELPER = "usr/local/bin/debian13-agent-help"
BUNDLE = upgrade.OFFICIAL_BUNDLE
GIT_FILES = [upgrade.GIT_DIR + leaf for leaf in (
    "objects/pack/pack-test.pack", "objects/pack/pack-test.idx", "refs/heads/stable", "HEAD", "refs/heads/latest")]


class UpgradeTests(unittest.TestCase):
    def put(self, path, data=b"", mode=0o644):
        target = self.root / path
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
        return target

    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        private = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="upgrade-commands-")))
        self.addCleanup(os.umask, os.umask(0o022))
        self.root = private / "rootfs"
        self.root.mkdir(mode=0o755)
        self.put(upgrade.IMAGE, b"debian13-agent-v1\n")
        self.put(upgrade.READY)
        self.put(upgrade.CONFIGURED, mode=0o600)
        self.put("usr/lib/os-release", b'ID=debian\nVERSION_ID="13"\n')
        self.put("etc/machine-id", b"1" * 32 + b"\n", 0o444)
        self.put("usr/bin/just", mode=0o755)
        self.put(HELPER, b"helper", 0o755)
        (self.root / ROUTER).parent.mkdir(parents=True)
        self.files = {ROUTER: (None, b"router", 0o644, 0)}
        for path in (USER, SOURCE):
            self.put(path, b"old")
            self.files[path] = upgrade.digest(b"old"), b"new", 0o644, 1000
        (self.root / upgrade.SOURCE / ".git").mkdir()
        self.checks = {HELPER: (upgrade.digest(b"helper"),)}
        self.agent = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir="/home/agent", pw_name="agent")
        self.enterContext(patch.object(upgrade, "ROOT", str(self.root)))
        self.enterContext(patch.dict(os.environ, WSL_DISTRO_NAME="离线副本"))
        self.enterContext(patch.object(upgrade.pwd, "getpwnam", return_value=self.agent))
        self.enterContext(patch.object(upgrade.pwd, "getpwuid", side_effect=lambda uid:
                                      self.agent if uid else SimpleNamespace(pw_name="root")))
        self.enterContext(patch.object(os, "getuid", return_value=0))
        self.enterContext(patch.object(os, "geteuid", return_value=0))
        self.chown = self.enterContext(patch.object(os, "fchown"))
        original = upgrade.trusted

        def simulated_owner(info, uid):
            return original(SimpleNamespace(st_mode=info.st_mode, st_uid=uid, st_gid=uid), uid)

        self.enterContext(patch.object(upgrade, "trusted", side_effect=simulated_owner))
        self.version = b"just 1.40.0\n"
        self.calls = []
        self.enterContext(patch.object(subprocess, "run", side_effect=self.just))

    def just(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        fixed = ("--no-dotenv", "--justfile", upgrade.RECIPE)
        return SimpleNamespace(stdout={
            ("--version",): self.version,
            (*fixed, "--list"): b"passwd memory",
            fixed: b"just -g list",
            (*fixed, "passwd", "magpie"): b"just -g passwd magpie show",
            (*fixed, "memory"): b"just -g memory status",
        }[tuple(argv[1:])])

    def call(self, *args, code=0, release=None):
        output = io.StringIO()
        result = 0
        with patch.object(upgrade.sys, "argv", ["upgrade", *args]), redirect_stdout(output):
            try:
                upgrade.main(self.files, self.checks, release)
            except SystemExit as exc:
                result = exc.code
        text = output.getvalue()
        self.assertEqual(result, code, text)
        self.assertRegex(text, r"\AUPGRADE:[ -~]+\n\Z")
        return text.strip().removeprefix("UPGRADE:")

    def probe(self, count=3):
        status = self.call("probe")
        self.assertRegex(status, rf"^PLAN:[0-9a-f]{{64}}:{count}$")
        return status.split(":")[1]

    def assert_old(self):
        for path in (USER, SOURCE):
            target = self.root / path
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertFalse((self.root / ROUTER).exists())
        self.assertFalse(list((self.root / "etc").glob(".debian13-upgrade-*")))

    def test_upgrade_current_and_agent_help_only(self):
        token = self.probe()
        self.assert_old()
        self.assertEqual(self.call("apply", token), "UPDATED")
        self.assertEqual(self.call("probe"), "CURRENT")
        self.assertEqual(self.call("apply", token, code=2), "CHANGED")
        self.assertEqual(sorted(c.args[1:] for c in self.chown.call_args_list),
                         [(0, 0), (1000, 1000), (1000, 1000)])
        for path, (_, data, mode, _) in self.files.items():
            self.assertEqual((self.root / path).read_bytes(), data)
            self.assertEqual(stat.S_IMODE((self.root / path).stat().st_mode), mode)
        self.assertEqual([argv[4:] for argv, _ in self.calls if "--justfile" in argv],
                         [["--list"], [], ["passwd", "magpie"], ["memory"]] * 2)
        for argv, kw in self.calls:
            self.assertEqual(argv[0], "/usr/bin/just")
            self.assertNotIn("-g", argv)
            if "--version" not in argv:
                self.assertEqual(argv[1:4], ["--no-dotenv", "--justfile",
                                            "/usr/local/share/debian13-agent/instance.just"])
            self.assertEqual((kw["user"], kw["group"], kw["extra_groups"]), (1000, 1000, ()))
            self.assertEqual(kw["cwd"], "/")
            self.assertEqual(kw["env"], {"HOME": "/nonexistent", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)

    def test_resume_mixed_state(self):
        self.put(SOURCE, b"new")
        self.put(ROUTER, b"router")
        self.assertEqual(self.call("apply", self.probe(1)), "UPDATED")
        self.assertEqual(self.chown.call_count, 1)

    def test_publication_order(self):
        module = "usr/local/lib/debian13-agent/memory_policy.py"
        command = "usr/local/bin/debian13-agent-memory"
        system = "usr/local/share/debian13-agent/instance.just"
        unit = upgrade.HOME + "/.config/systemd/user/paseo.service"
        generator = upgrade.GENERATORS + "/60-debian13-agent-memory"
        for path in (unit, generator, system, command, module):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            self.files[path] = None, path.encode(), 0o644, upgrade.owner(path)
        published = []
        original = upgrade.rename

        def record(src, name, dst, target, flags):
            original(src, name, dst, target, flags)
            folder = Path(os.readlink(f"/proc/self/fd/{dst}"))
            published.append(str((folder / target).relative_to(self.root)))

        with patch.object(upgrade, "rename", side_effect=record):
            self.assertEqual(self.call("apply", self.probe(8)), "UPDATED")
        self.assertEqual(published[-2:], [SOURCE, USER])
        for dependency in (module, ROUTER):
            self.assertLess(published.index(dependency), published.index(command))
        for consumer in (system, unit, generator):
            self.assertLess(published.index(command), published.index(consumer))

    def test_legacy_upgrade_does_not_require_git(self):
        git = self.root / upgrade.SOURCE / ".git"
        token = self.probe()
        git.rename(self.root / "original")
        self.assertEqual(self.probe(), token)
        git.symlink_to(self.root / "original")
        self.assertEqual(self.call("apply", token), "UPDATED")

    def test_agent_executable_checks(self):
        for path, mode in (("usr/local/sbin/debian13-agent-bind-windows", 0o750),
                           (upgrade.HOME + "/.local/lib/magpie-windows-web/bridge.py", 0o655)):
            self.checks[path] = (upgrade.digest(b"checked"),)
            target = self.put(path, b"checked", mode)
            self.assertEqual(self.call("probe", code=2), "CONFLICT:" + path)
            target.chmod(0o755)
            self.probe()

    def test_agent_directory_traversal(self):
        (self.root / "home/agent").chmod(0o700)
        (self.root / "etc").chmod(0o700)
        self.probe()
        recipe = upgrade.RECIPE.lstrip("/")
        self.files[recipe] = None, b"recipe", 0o644, 0
        directory = (self.root / recipe).parent
        directory.mkdir(parents=True, mode=0o750)
        self.assertEqual(self.call("probe", code=2), "CONFLICT:" + recipe)
        directory.chmod(0o755)
        (self.root / HELPER).parent.chmod(0o750)
        self.assertEqual(self.call("probe", code=2), "CONFLICT:" + HELPER)
        (self.root / HELPER).parent.chmod(0o755)
        (self.root / "home").chmod(0o700)
        self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")

    def test_identity_and_known_permissions(self):
        with patch.object(os, "geteuid", return_value=1000):
            self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")
        for path in (upgrade.IMAGE, upgrade.CONFIGURED, upgrade.READY, "usr/lib/os-release"):
            target = self.root / path
            data = target.read_bytes()
            target.write_bytes(b"other")
            self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")
            target.write_bytes(data)
        self.agent.pw_uid = 123
        self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")
        self.agent.pw_uid = 1000
        self.version = b"just 1.39.0\n"
        self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")
        self.version = b"just 2.0.0\n"
        self.assertEqual(self.call("probe", code=2), "UNSUPPORTED")
        self.version = b"just 1.51.3\n"
        self.probe()
        self.assert_old()

    def test_token_binds_identity_plan_and_inode(self):
        for change in (lambda: os.environ.update(WSL_DISTRO_NAME="another"),
                       lambda: self.put("replacement", b"2" * 32).replace(self.root / "etc/machine-id"),
                       lambda: self.files.update({ROUTER: (None, b"changed", 0o644, 0)}),
                       lambda: self.put("replacement", b"old").replace(self.root / USER)):
            token = self.probe()
            change()
            self.assertEqual(self.call("apply", token, code=2), "CHANGED")
            self.assert_old()

    def test_conflict_and_unsafe_paths(self):
        target = self.root / USER
        for path in (HELPER, ROUTER, USER):
            self.put(path, b"custom", 0o755 if path == HELPER else 0o644)
            self.assertEqual(self.call("probe", code=2), "CONFLICT:" + path)
            (self.root / path).unlink()
            if path == HELPER:
                self.put(HELPER, b"helper", 0o755)
        for create in (lambda: target.symlink_to(self.root / SOURCE), lambda: os.mkfifo(target),
                       lambda: os.link(self.put("other", b"old"), target), lambda: self.put(USER, b"old", 0o666)):
            create()
            self.assertEqual(self.call("probe", code=2), "CONFLICT:" + USER)
            target.unlink()
        target.parent.rmdir()
        target.parent.symlink_to((self.root / SOURCE).parent)
        self.assertEqual(self.call("probe", code=2), "CONFLICT:" + USER)
        self.chown.assert_not_called()

    def test_lock_contention(self):
        with (self.root / upgrade.IMAGE).open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertEqual(self.call("probe", code=1), "FAILED")
        self.assert_old()

    def test_large_runtime_metadata_only(self):
        node = upgrade.HOME + "/.local/bin/node"
        js = upgrade.HOME + "/.local/lib/index.js"
        self.checks.update({node: (), js: ()})
        runtime = self.put(node, b"node", 0o755)
        script = self.put(js, b"js")
        with runtime.open("r+b") as stream:
            stream.truncate(64 << 20)
        self.probe()
        runtime.chmod(0o644)
        self.assertEqual(self.call("probe", code=2), "CONFLICT:" + node)
        runtime.chmod(0o755)
        script.write_bytes(b"")
        self.assertEqual(self.call("probe", code=2), "CONFLICT:" + js)

    def test_create_and_rollback_generators_directory(self):
        directory = self.root / upgrade.GENERATORS
        directory.parent.mkdir()
        self.files[upgrade.GENERATORS + "/60-test"] = None, b"generator", 0o755, 0
        token = self.probe(4)
        self.assertFalse(directory.exists())
        with patch.object(upgrade, "navigation", side_effect=RuntimeError):
            self.assertEqual(self.call("apply", token, code=1), "FAILED")
        self.assertFalse(directory.exists())
        self.assert_old()
        self.assertEqual(self.call("apply", self.probe(4)), "UPDATED")
        self.assertEqual((directory / "60-test").read_bytes(), b"generator")

    def test_write_and_verification_rollback(self):
        token = self.probe()
        self.chown.side_effect = [None, OSError()]
        self.assertEqual(self.call("apply", token, code=1), "FAILED")
        self.assert_old()
        self.chown.side_effect = None
        with patch.object(upgrade, "navigation", side_effect=RuntimeError("不可输出")):
            self.assertEqual(self.call("apply", self.probe(), code=1), "FAILED")
        self.assert_old()

    def test_interrupt_on_either_side_of_final_exchange(self):
        original = upgrade.rename
        for completed in (False, True):
            def interrupt(src, name, dst, target, flags):
                last = target == "justfile" and os.path.samefile(f"/proc/self/fd/{dst}", (self.root / USER).parent)
                if last and not completed:
                    raise KeyboardInterrupt
                original(src, name, dst, target, flags)
                if last:
                    raise KeyboardInterrupt

            with self.subTest(completed=completed), patch.object(upgrade, "rename", side_effect=interrupt):
                self.assertEqual(self.call("apply", self.probe(), code=1), "FAILED")
                self.assert_old()

    def test_interrupted_exchange_keeps_backup_when_target_changed(self):
        original = upgrade.rename

        def interrupt(src, name, dst, target, flags):
            original(src, name, dst, target, flags)
            if target == "justfile" and os.path.samefile(f"/proc/self/fd/{dst}", (self.root / USER).parent):
                self.put(USER, b"concurrent")
                raise KeyboardInterrupt

        with patch.object(upgrade, "rename", side_effect=interrupt):
            self.assertEqual(self.call("apply", self.probe(), code=1), "ROLLBACK_FAILED")
        self.assertEqual((self.root / USER).read_bytes(), b"concurrent")
        backups = list((self.root / "etc").glob(".debian13-upgrade-*/*"))
        self.assertEqual([p.read_bytes() for p in backups], [b"old"])

    def test_cleanup_failure_is_committed(self):
        for operation in ("unlink", "rmdir"):
            with self.subTest(operation=operation):
                token = self.probe()
                with patch.object(os, operation, side_effect=OSError):
                    self.assertEqual(self.call("apply", token, code=1), "CLEANUP_FAILED")
                self.assertEqual(self.call("probe"), "CURRENT")
                self.assertTrue(list((self.root / "etc").glob(".debian13-upgrade-*")))
                self.put(USER, b"old")
                self.put(SOURCE, b"old")
                (self.root / ROUTER).unlink()

    def test_replacement_during_exchange_is_preserved(self):
        original = upgrade.rename

        def replace(src, name, dst, target, flags):
            if target == "justfile" and os.path.samefile(f"/proc/self/fd/{dst}", (self.root / USER).parent):
                (self.root / USER).unlink()
                (self.root / USER).symlink_to(self.root / SOURCE)
            original(src, name, dst, target, flags)

        with patch.object(upgrade, "rename", side_effect=replace):
            self.assertEqual(self.call("apply", self.probe(), code=1), "ROLLBACK_FAILED")
        self.assertTrue((self.root / USER).is_symlink())
        self.assertEqual((self.root / SOURCE).read_bytes(), b"old")

    def test_parent_replacement_after_write(self):
        parent = (self.root / USER).parent
        moved = self.root / "moved"

        def replace():
            parent.rename(moved)
            parent.symlink_to((self.root / SOURCE).parent)

        with patch.object(upgrade, "navigation", side_effect=replace):
            self.assertEqual(self.call("apply", self.probe(), code=1), "ROLLBACK_FAILED")
        self.assertTrue(parent.is_symlink())
        self.assertEqual((moved / "justfile").read_bytes(), b"old")
        self.assertEqual((self.root / SOURCE).read_bytes(), b"old")

    def test_preserve_concurrent_edit_on_rollback(self):
        def edit():
            self.put(USER, b"custom")
            raise RuntimeError

        with patch.object(upgrade, "navigation", side_effect=edit):
            self.assertEqual(self.call("apply", self.probe(), code=1), "ROLLBACK_FAILED")
        self.assertEqual((self.root / USER).read_bytes(), b"custom")
        self.assertEqual((self.root / SOURCE).read_bytes(), b"old")
        self.assertFalse((self.root / ROUTER).exists())

    def test_preserve_edit_through_preexisting_fd(self):
        with (self.root / USER).open("r+b") as stream:
            def edit():
                stream.write(b"concurrent")
                stream.flush()
                raise RuntimeError

            with patch.object(upgrade, "navigation", side_effect=edit):
                self.assertEqual(self.call("apply", self.probe(), code=1), "ROLLBACK_FAILED")
        self.assertEqual((self.root / USER).read_bytes(), b"concurrent")
        self.assertEqual((self.root / SOURCE).read_bytes(), b"old")

    def release_fixture(self):
        self.release = {"latest": "test"}
        self.guard = "index-main-v1"
        self.pending = self.root / "etc" / upgrade.PENDING
        self.locks = [self.root / path for path in upgrade.GIT_LOCKS]
        self.extra = {}
        for path in [*GIT_FILES, BUNDLE]:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            mode = 0o444 if path.endswith((".pack", ".idx")) else 0o644
            self.extra[path] = None, path.encode(), mode, upgrade.owner(path)
        self.put(GIT_FILES[3], b"main")
        self.put(BUNDLE, b"previous")
        self.put(USER, b"custom-user")
        self.put(SOURCE, b"custom-source")
        self.enterContext(patch.object(upgrade, "upgrade_guard", create=True, side_effect=lambda *_: self.guard))
        self.enterContext(patch.object(upgrade, "upgrade_targets", create=True, return_value=self.extra))
        self.resolve = self.enterContext(patch.object(upgrade, "resolve_upgrade", create=True,
                                                       side_effect=self.resolve_release))

    def resolve_release(self, files, checks, release, pending):
        resolved = {}
        for path, (_, data, mode, uid) in {**files, **self.extra}.items():
            target = self.root / path
            old = target.read_bytes() if target.exists() else None
            sha = upgrade.digest(old) if old is not None else None
            if pending and pending["files"][path]["after"] == sha:
                data = old
            elif path in (USER, SOURCE) and not old.startswith(b"merged:"):
                self.assertTrue(old.startswith(b"custom-"))
                data = b"merged:" + old
            elif path in (USER, SOURCE):
                data = old
            resolved[path] = sha, data, mode, uid
        return resolved, checks, pending["notes"] if pending else ":MERGED:0"

    def release_call(self, *args, code=0):
        return self.call(*args, code=code, release=self.release)

    def release_token(self, count=9, resume=False):
        plan = self.release_call("probe")
        self.assertRegex(plan, rf"^PLAN:[0-9a-f]{{64}}:{count}:MERGED:{int(resume)}$")
        return plan.split(":")[1]

    def crash_after(self, path):
        # 不让普通异常处理代替断电现场；子进程只操作本测试的临时树。
        token = self.release_token()
        original = upgrade.rename

        def stop(src, name, dst, target, flags):
            original(src, name, dst, target, flags)
            if Path(os.readlink(f"/proc/self/fd/{dst}")) / target == self.root / path:
                os._exit(73)

        pid = os.fork()
        if not pid:
            try:
                with patch.object(upgrade, "rename", side_effect=stop):
                    self.release_call("apply", token)
            finally:
                os._exit(74)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 73)
        self.assertTrue(self.pending.is_file())
        expected = upgrade.GIT_LOCKS.index(path) + 1 if path in upgrade.GIT_LOCKS else len(self.locks)
        self.assertEqual(sum(lock.is_file() for lock in self.locks), expected)

    def assert_released(self):
        self.assertFalse(self.pending.exists())
        self.assertFalse(any(lock.exists() for lock in self.locks))

    def test_release_publication_order_guard_and_cleanup(self):
        self.release_fixture()
        token = self.release_token()
        self.assert_released()
        original = upgrade.rename
        published = []

        def record(src, name, dst, target, flags):
            original(src, name, dst, target, flags)
            path = str((Path(os.readlink(f"/proc/self/fd/{dst}")) / target).relative_to(self.root))
            if path in self.files or path in self.extra:
                self.assertTrue(all(stat.S_IMODE(lock.stat().st_mode) == 0o600 for lock in self.locks))
                self.assertEqual(stat.S_IMODE(self.pending.stat().st_mode), 0o600)
                self.assertNotIn(b"custom-", self.pending.read_bytes())
                published.append(path)

        with patch.object(upgrade, "rename", side_effect=record), \
                patch.object(upgrade, "navigation", side_effect=lambda: published.append("verify")):
            self.assertEqual(self.release_call("apply", token), "UPDATED")
        self.assertEqual(published, [ROUTER, SOURCE, USER, *GIT_FILES, "verify", BUNDLE])
        self.assertEqual(self.resolve.call_count, 2)
        self.assert_released()
        self.assertEqual(self.release_call("probe"), "CURRENT:MERGED:0")

    def test_interrupted_pending_publication(self):
        self.release_fixture()
        with patch.object(upgrade, "rename", side_effect=KeyboardInterrupt):
            self.assertEqual(self.release_call("apply", self.release_token(), code=1), "FAILED")
        self.assert_released()
        self.assertFalse(list((self.root / "etc").glob(".debian13-upgrade-*")))

    def test_release_pending_cleanup_failure(self):
        self.release_fixture()
        original = os.unlink

        def fail(path, **opts):
            if path == upgrade.PENDING:
                self.assertFalse(any(lock.exists() for lock in self.locks))
                raise OSError
            original(path, **opts)

        with patch.object(os, "unlink", side_effect=fail):
            self.assertEqual(self.release_call("apply", self.release_token(), code=1), "CLEANUP_FAILED")
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.release_call("apply", self.release_token(0, True)), "UPDATED")
        self.assert_released()

    def test_resume_after_partial_lock_acquisition(self):
        self.release_fixture()
        self.crash_after(upgrade.GIT_LOCKS[2])
        lock = self.locks[2]
        saved = lock.read_bytes()
        lock.write_bytes(b"other")
        self.assertEqual(self.release_call("probe", code=2), "PENDING")
        self.assertEqual(lock.read_bytes(), b"other")
        lock.write_bytes(saved)
        self.assertEqual(self.release_call("apply", self.release_token(9, True)), "UPDATED")
        self.assert_released()

    def test_release_rejects_foreign_locks_and_stale_guard(self):
        self.release_fixture()
        token = self.release_token()
        for lock in self.locks:
            lock.write_bytes(b"other")
            self.assertEqual(self.release_call("probe", code=2), "BRANCH")
            self.assertEqual(self.release_call("apply", token, code=2), "BRANCH")
            self.assertEqual(lock.read_bytes(), b"other")
            lock.unlink()
        self.guard = "changed"
        self.assertEqual(self.release_call("apply", token, code=2), "CHANGED")
        self.assert_released()

    def test_release_racing_lock(self):
        self.release_fixture()
        token = self.release_token()
        original = upgrade.rename

        def race(src, name, dst, target, flags):
            if target == "HEAD.lock":
                self.locks[1].write_bytes(b"foreign")
            original(src, name, dst, target, flags)

        with patch.object(upgrade, "rename", side_effect=race):
            self.assertEqual(self.release_call("apply", token, code=2), "BRANCH")
        self.assertEqual(self.locks[1].read_bytes(), b"foreign")
        self.assertFalse(self.locks[0].exists())
        self.assertFalse(self.pending.exists())

    def test_release_guard_changed_during_verification(self):
        self.release_fixture()
        with patch.object(upgrade, "navigation", side_effect=lambda: setattr(self, "guard", "modified")):
            self.assertEqual(self.release_call("apply", self.release_token(), code=2), "CHANGED")
        self.assertEqual((self.root / USER).read_bytes(), b"custom-user")
        self.assertEqual((self.root / GIT_FILES[3]).read_bytes(), b"main")
        self.assertEqual((self.root / BUNDLE).read_bytes(), b"previous")
        self.assert_released()

    def test_guard_changed_during_resolution(self):
        self.release_fixture()

        def change(*args):
            self.guard = "changed"
            return self.resolve_release(*args)

        self.resolve.side_effect = change
        self.assertEqual(self.release_call("probe", code=2), "CHANGED")
        self.assert_released()

    def test_release_failure_after_bundle_exchange_rolls_everything_back(self):
        self.release_fixture()
        original = upgrade.rename

        def fail(src, name, dst, target, flags):
            original(src, name, dst, target, flags)
            if target == "official.bundle":
                raise KeyboardInterrupt

        with patch.object(upgrade, "rename", side_effect=fail):
            self.assertEqual(self.release_call("apply", self.release_token(), code=1), "FAILED")
        self.assertEqual((self.root / USER).read_bytes(), b"custom-user")
        self.assertEqual((self.root / BUNDLE).read_bytes(), b"previous")
        self.assertFalse((self.root / GIT_FILES[4]).exists())
        self.assert_released()

    def test_release_resume_partial_merge_and_refuse_drift(self):
        self.release_fixture()
        self.crash_after(SOURCE)
        evidence = list((self.root / "etc").glob(".debian13-upgrade-*/*"))
        self.assertTrue(evidence)
        self.assertEqual((self.root / SOURCE).read_bytes(), b"merged:custom-source")
        self.assertEqual((self.root / BUNDLE).read_bytes(), b"previous")
        self.guard = "wrong"
        self.assertEqual(self.release_call("probe", code=2), "PENDING")
        self.guard = "index-main-v1"
        self.put(USER, b"changed")
        self.assertEqual(self.release_call("probe", code=2), "PENDING")
        self.put(USER, b"custom-user")
        token = self.release_token(7, True)
        with patch.object(upgrade, "navigation", side_effect=RuntimeError):
            self.assertEqual(self.release_call("apply", token, code=1), "FAILED")
        self.assertTrue(self.pending.exists())
        self.assertFalse(any(lock.exists() for lock in self.locks))
        self.assertEqual(self.release_call("apply", self.release_token(7, True)), "UPDATED")
        self.assertEqual((self.root / USER).read_bytes(), b"merged:custom-user")
        self.assertEqual((self.root / SOURCE).read_bytes(), b"merged:custom-source")
        self.assertTrue(all(path.exists() for path in evidence))
        self.assert_released()

    def test_release_resume_after_bundle_does_not_resolve_again(self):
        self.release_fixture()
        self.crash_after(BUNDLE)
        self.resolve.reset_mock()
        with patch.dict(self.files, {ROUTER: (None, b"new-router", 0o644, 0)}):
            self.assertEqual(self.release_call("probe", code=2), "PENDING")
        with patch.dict(self.checks, {HELPER: ()}):
            self.assertEqual(self.release_call("probe", code=2), "PENDING")
        self.assertEqual(self.release_call("apply", self.release_token(0, True)), "UPDATED")
        self.resolve.assert_not_called()
        self.assert_released()

    def test_release_resume_after_latest_needs_consistent_prefix(self):
        self.release_fixture()
        self.crash_after(GIT_FILES[-1])
        self.assertEqual((self.root / BUNDLE).read_bytes(), b"previous")
        self.put(USER, b"custom-user")
        self.assertEqual(self.release_call("probe", code=2), "PENDING")
        self.put(USER, b"merged:custom-user")
        self.assertEqual(self.release_call("apply", self.release_token(1, True)), "UPDATED")
        self.assert_released()

    def test_release_malformed_pending(self):
        self.release_fixture()
        for data in (b"{", b"[]", json.dumps({"version": 2}).encode()):
            self.put("etc/" + upgrade.PENDING, data, 0o600)
            self.assertEqual(self.release_call("probe", code=2), "PENDING")
            self.assertEqual(self.pending.read_bytes(), data)
        self.resolve.assert_not_called()
