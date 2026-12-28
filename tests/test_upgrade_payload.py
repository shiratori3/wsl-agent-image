"""对照已校验的官方模板历史，在临时目录串联交付清单、升级事务与命令导航。"""

import ast
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import unittest
from unittest.mock import patch

import test_upgrade_commands as transaction


PROJECT = Path(__file__).resolve().parents[1]
PAYLOAD = runpy.run_path(str(PROJECT / "lib/upgrade_payload.py"))
JUST = shutil.which("just")
VERSIONS, BUNDLE, LEGACY = PAYLOAD["release"]()
GIT = transaction.upgrade.GIT_DIR
SVC = "dot_config/systemd/user/paseo.service"
ACTIVE = "home/agent/.config/systemd/user/paseo.service"
SOURCE = transaction.upgrade.SOURCE + "/" + SVC
RC = "home/agent/.zshrc"
SRC_RC = transaction.upgrade.SOURCE + "/dot_zshrc"
ZSH = "home/agent/.config/zsh/"
SRC_ZSH = transaction.upgrade.SOURCE + "/dot_config/zsh/"
RUN = subprocess.run


class PayloadTests(unittest.TestCase):
    def test_pinned_attachment_and_scope(self):
        data = PAYLOAD["bound"]((PROJECT / "Prepare-WSL.ps1").read_bytes())
        entry = ast.parse(data).body[-1].value
        self.assertEqual(entry.func.id, "main")
        files, checks, release = map(ast.literal_eval, entry.args)
        self.assertEqual(release, (VERSIONS, BUNDLE, LEGACY))
        self.assertEqual(BUNDLE, PAYLOAD["TEAM"]["payload"]()[transaction.upgrade.OFFICIAL_BUNDLE][0])
        self.assertEqual((files, checks), PAYLOAD["manifest"]())
        self.assertTrue(files.keys().isdisjoint(checks))
        self.assertEqual(len(files), 49)
        self.assertEqual([len(tree) for _, tree in VERSIONS[:4]], [3, 5, 5, 18])
        self.assertEqual(len(VERSIONS[-1][1]), 18)
        self.assertEqual(len(LEGACY), 3)
        self.assertEqual(len([p for p in files if p.startswith(ZSH)]), 11)
        self.assertIn(RC, files)
        self.assertIn(SRC_RC, files)
        self.assertNotIn("dot_config/zsh/99.local.sh", VERSIONS[-1][1])
        self.assertEqual(files[transaction.USER][1], files[transaction.SOURCE][1])
        self.assertEqual(files[transaction.USER][1], files["usr/local/share/debian13-agent/instance.just"][1])
        templates = PAYLOAD["TEAM"]["payload"]()
        for path, (_, data, mode, uid) in files.items():
            self.assertEqual((data, mode, uid), templates[path])
            if uid:
                self.assertTrue(path.startswith((ZSH, SRC_ZSH)) or Path(path).name in (
                    "justfile", "paseo.service", "magpie-windows-web.service", "agentapps.slice",
                    "debian13-agent-opencode.service", "dot_zshenv", "dot_zshrc", ".zshenv", ".zshrc"))
            self.assertNotRegex(path, r"password|\.git|\.json|debian13-agent-init$|99\.local|p10k")

    def test_shipped_guide_covers_direct_overwrites(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            with self.subTest(distro=distro):
                image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": distro})
                guide = image["delivery_files"]()["files/快速开始.md"].decode()
                scope = guide.split("### 直接覆盖的系统组件\n", 1)[1].split("\n###", 1)[0]
                system = PAYLOAD["_system"](image["SLUG"], image["TEAM"]["LIB"])
                self.assertEqual(len(system), 13)
                for path in system:
                    parent, name = path.rsplit("/", 1)
                    self.assertTrue(any(f"`/{path}`" in line or
                                        (f"`/{parent}/`" in line and f"`{name}`" in line)
                                        for line in scope.splitlines()), path)

    def test_export_preserves_checked_history_without_git(self):
        module = runpy.run_path(str(PROJECT / "lib/export_templates.py"))
        with patch.object(subprocess, "Popen", side_effect=AssertionError):
            self.assertEqual(module["export"](), module["BASELINE"].read_bytes())
        with patch.object(Path, "read_bytes", return_value=b"{}"):
            with self.assertRaisesRegex(ValueError, "官方模板历史摘要不符"):
                module["export"]()

    def test_export_appends_only_changed_templates(self):
        module = runpy.run_path(str(PROJECT / "lib/export_templates.py"))
        original = json.loads(module["BASELINE"].read_bytes())
        read = module["_read"]

        def changed(name):
            return b"changed\n" if name == module["SOURCES"][SVC] else read(name)

        with patch.dict(module["export"].__globals__, _read=changed):
            updated = json.loads(module["export"]())
        changes = {SVC: ["changed\n"]}
        material = json.dumps([original["versions"][-1][0], changes], sort_keys=True, separators=(",", ":"))
        self.assertEqual(updated["versions"].pop(), [hashlib.sha256(material.encode()).hexdigest()[:40], changes])
        self.assertEqual(updated, original)

    @unittest.skipUnless(JUST, "需要 just")
    def test_attachment_navigation_with_real_just(self):
        files, _ = PAYLOAD["manifest"]()
        case = transaction.UpgradeTests()
        self.addCleanup(case.doCleanups)
        run = subprocess.run
        case.setUp()
        router = case.put(transaction.ROUTER, files[transaction.ROUTER][1])
        recipe = files[transaction.USER][1].replace(b"/" + transaction.ROUTER.encode(), os.fsencode(router))
        case.put(transaction.USER, recipe)
        system = case.put("usr/local/share/debian13-agent/instance.just", recipe)

        def isolated(argv, **opts):
            home = str(case.root / "home/agent")
            return run([JUST, *argv[1:]], cwd=home, env=dict(opts["env"], HOME=home),
                       stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=5)

        with patch.object(subprocess, "run", side_effect=isolated), patch.object(transaction.upgrade, "RECIPE", str(system)):
            transaction.upgrade.navigation()
            # 真实升级不执行用户可替换的配方；只在本测试创建的隔离 HOME 验证全局查找。
            for args, expected in (([], b"just -g list"), (["memory"], b"just -g memory status"),
                                   (["passwd", "magpie"], b"just -g passwd magpie show")):
                self.assertIn(expected, transaction.upgrade.just("--no-dotenv", "-g", *args))


class ReleasedUpgrade(unittest.TestCase):
    def git(self, *args):
        return RUN(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=test",
                    "-c", "user.email=test@example.invalid", *args], cwd=self.root / transaction.upgrade.SOURCE,
                   env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                        "GIT_ALLOW_PROTOCOL": "", "GIT_ATTR_NOSYSTEM": "1"},
                   check=True, capture_output=True).stdout

    def setUp(self):
        case = transaction.UpgradeTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root, self.put = case.root, case.put
        self.u = transaction.upgrade
        # 与附件相同的命名空间，沿用事务测试的身份、属主和导航替身。
        for name in ("official_history.py", "upgrade_policy.py", "upgrade_init.py"):
            exec(compile((PROJECT / "lib" / name).read_bytes(), name, "exec"), vars(self.u))
        self.files, self.checks = PAYLOAD["manifest"]()
        self.release = (VERSIONS, BUNDLE, LEGACY)
        for path, (_, _, mode, uid) in self.files.items():
            if not uid and not path.startswith("etc/"):
                self.put(path, b"custom-system", mode)
        (self.root / "etc/systemd").mkdir(exist_ok=True)
        for path, interfaces in self.checks.items():
            if interfaces:
                self.put(path, (PROJECT / "assets/setup" / Path(path).name).read_bytes() + b"\n# fixture\n")
            else:
                self.put(path, b"runtime", 0o755)
        self.factory(0)
        self.git("init", "--template=", "-b", "main")
        self.git("add", "--", *VERSIONS[0][1], *LEGACY[0][1])
        self.git("commit", "-m", "old")
        self.tip = self.git("rev-parse", "HEAD")
        for name in ("HEAD", "refs/heads/main", "index"):
            (self.root / GIT / name).chmod(0o600)

    def factory(self, index):
        defaults = {}
        version, tree = VERSIONS[index]
        for key, data in (tree | dict(LEGACY).get(version, {})).items():
            self.put(self.u.SOURCE + "/" + key, data)
            self.put(self.u.HOME + "/." + key[4:], data)
            defaults["." + key[4:]] = self.u.digest(data)
        self.put(self.u._DEFAULTS, json.dumps(defaults).encode())

    def probe(self):
        return self.u.run(self.files, self.checks, ["probe"], self.release)

    def update(self, plan=None):
        parts = (plan or self.probe()).split(":")
        self.assertEqual(parts[0], "PLAN")
        self.assertEqual(self.u.run(self.files, self.checks, ["apply", parts[1]], self.release), "UPDATED")

    def reset_repository(self, branch=None, *, templates=False, index_mode=None):
        git = self.root / GIT
        if git.is_dir():
            shutil.rmtree(git)
        if branch:
            self.git("init", "-b", branch, *([] if templates else ["--template="]))
        if index_mode is not None:
            # 不依赖本机 Git 是否为 read-tree --empty 添加 TREE 扩展。
            body = b"DIRC" + (2).to_bytes(4) + bytes(4)
            self.put(GIT + "index", body + hashlib.sha1(body).digest(), index_mode)
        return git

    def snapshot_tree(self, *, identities=True):
        result = {}
        for path in self.root.rglob("*"):
            info = path.lstat()
            data = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
            if stat.S_ISLNK(info.st_mode):
                data = os.readlink(path)
            identity = (info.st_ino, info.st_ctime_ns) if identities else ()
            result[path.relative_to(self.root)] = info.st_mode, data, identity
        return result

    def init_plan(self, resume=False, *, base=0):
        before = self.snapshot_tree()
        plan = self.probe()
        self.assertTrue(plan.startswith("PLAN:") and plan.endswith(f":{int(resume)}:INIT"), plan)
        self.assertEqual(plan.split(":")[3:5], [VERSIONS[base][0], VERSIONS[-1][0]])
        # 取消就是不发送 apply；再次预览不能留下锁、索引、仓库或待决记录。
        self.assertEqual(self.probe(), plan)
        self.assertEqual(self.snapshot_tree(), before)
        return plan

    def assert_initialized(self, *, base=0):
        self.assertEqual(self.git("symbolic-ref", "HEAD"), b"refs/heads/stable\n")
        for name, versions in (("stable", VERSIONS[:base + 1]), ("latest", VERSIONS)):
            oid = self.u.official_pack(versions)[0]
            self.assertEqual(self.git("rev-parse", name), oid.encode() + b"\n")
        self.assertEqual(self.git("ls-files").decode().splitlines(), sorted(VERSIONS[base][1]))
        self.git("diff-index", "--cached", "--exit-code", "stable", "--")
        self.git("fsck", "--strict")
        self.assertFalse((self.root / "etc" / self.u.PENDING).exists())
        self.assertFalse(any((self.root / GIT).rglob("*.lock")))
        before = self.snapshot_tree()
        current = self.probe()
        self.assertTrue(current.startswith("CURRENT:"), current)
        self.assertEqual(self.probe(), current)
        self.assertEqual(self.snapshot_tree(), before)

    def test_init_missing_git_private_layers_and_cancel(self):
        self.reset_repository()
        old, new = (VERSIONS[i][1][SVC] for i in (0, -1))
        source = self.put(SOURCE, old + b"# private-source\n")
        active = self.put(ACTIVE, old + b"# private-active\n")
        protected = [self.put(folder + "/" + name, b"private-secret", 0o600)
                     for folder, name in ((self.u.SOURCE, "private_dot_ssh/id_ed25519"),
                                          (self.u.SOURCE, "unknown-private"),
                                          (self.u.SOURCE, "dot_config/zsh/99.local.sh"),
                                          (self.u.HOME, ".paseo/config.json"))]
        inodes = [p.stat().st_ino for p in protected]
        plan = self.init_plan()
        self.assertTrue(plan.endswith(":2:0:0:INIT"), plan)
        self.assertRegex(plan, r"^PLAN:[0-9a-f]{64}:\d+:[0-9a-f]{40}:[0-9a-f]{40}:2:0:0:INIT$")
        # 走正式附件的输出入口，同时核对待决记录中没有原文或未知文件名。
        remove = self.u.remove_pending

        def check_record(etc, pending):
            record = (self.root / "etc" / self.u.PENDING).read_bytes()
            for marker in (b"private-", b"unknown-private", b"id_ed25519", b"99.local.sh"):
                self.assertNotIn(marker, record)
            remove(etc, pending)

        with patch.object(self.u, "remove_pending", side_effect=check_record) as cleanup:
            self.assertEqual(transaction.UpgradeTests.call(self, "probe", release=self.release), plan)
            self.assertEqual(transaction.UpgradeTests.call(self, "apply", plan.split(":")[1],
                                                           release=self.release), "UPDATED")
            cleanup.assert_called_once()
        self.assertEqual(source.read_bytes(), new + b"# private-source\n")
        self.assertEqual(active.read_bytes(), new + b"# private-active\n")
        self.assertEqual([p.stat().st_ino for p in protected], inodes)
        self.assertTrue(all(p.read_bytes() == b"private-secret" for p in protected))
        self.assert_initialized()
        # 包括不可达对象，不能先把私有内容写进对象库再丢弃引用。
        objects = self.git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
        self.assertEqual(set(objects), set(self.git("rev-list", "--objects", "--no-object-names",
                                                    "latest").splitlines()))

    def test_init_main_empty_index_preserves_mode(self):
        git = self.reset_repository("main", index_mode=0o600)
        self.update(self.init_plan())
        self.assertEqual(stat.S_IMODE((git / "index").stat().st_mode), 0o600)
        self.assert_initialized()

    def test_init_five_file_baseline(self):
        self.reset_repository()
        self.factory(1)
        self.assertEqual(len(VERSIONS[1][1]), 5)
        self.update(self.init_plan(base=1))
        self.assert_initialized(base=1)

    def test_init_master_default_templates(self):
        git = self.reset_repository("master", templates=True)
        samples = {p: p.read_bytes() for p in (git / "hooks").glob("*.sample")}
        self.update(self.init_plan())
        self.assertEqual({p: p.read_bytes() for p in samples}, samples)
        self.assert_initialized()

    def test_init_read_tree_empty_index(self):
        git = self.reset_repository("master")
        self.git("read-tree", "--empty")
        index = git / "index"
        index.chmod(0o644)
        self.update(self.init_plan())
        self.assertEqual(stat.S_IMODE(index.stat().st_mode), 0o644)
        self.assert_initialized()

    def assert_init_refused(self, reason="REPOSITORY"):
        before = self.snapshot_tree()
        self.assertEqual(transaction.UpgradeTests.call(self, "probe", code=2, release=self.release), reason)
        self.assertEqual(self.snapshot_tree(), before)

    def test_init_rejects_incomplete_or_linked_repository(self):
        git = self.root / GIT
        (git / "index").unlink()
        self.assert_init_refused()
        git.rename(self.root / "original")
        git.symlink_to(self.root / "original")
        self.assert_init_refused()
        git.unlink()
        git.mkdir()
        self.assert_init_refused()
        self.reset_repository("main")
        (git / "objects").rename(self.root / "objects")
        (git / "objects").symlink_to(self.root / "objects")
        self.assert_init_refused()

    def test_init_rejects_nonstandard_unborn_repository(self):
        for name, content in (("index", b"broken"), ("hooks/pre-commit", b"#!/bin/sh\nexit 1\n"),
                              ("objects/info/alternates", b"../../outside\n"),
                              ("refs/heads/other", self.tip), ("logs/HEAD", b"unknown history\n")):
            with self.subTest(name=name):
                self.reset_repository("master")
                self.put(GIT + name, content, 0o755 if name.startswith("hooks/") else 0o644)
                self.assert_init_refused()
        self.reset_repository("main")
        self.git("config", "core.hooksPath", "custom")
        self.assert_init_refused()
        self.reset_repository("main")
        self.git("add", "--", SVC)
        self.assert_init_refused()
        self.reset_repository("main")
        self.git("hash-object", "-w", "--", SVC)
        self.assert_init_refused()

    def test_init_requires_source_baseline_and_managed_files(self):
        self.reset_repository()
        for path in (SOURCE, ACTIVE, SRC_RC, RC):
            with self.subTest(path=path):
                target = self.root / path
                data = target.read_bytes()
                target.unlink()
                self.assert_init_refused("MISSING:" + path)
                target.write_bytes(data)
        source = (self.root / self.u.SOURCE).rename(self.root / "source")
        self.assert_init_refused("SOURCE")
        source.rename(self.root / self.u.SOURCE)
        self.put(self.u._DEFAULTS, b"{}")
        self.assert_init_refused("BASELINE")

    def test_init_changed_since_probe(self):
        self.reset_repository()
        token = self.init_plan().split(":")[1]
        self.git("init", "--template=", "-b", "main")
        before = self.snapshot_tree()
        self.assertEqual(self.u.run(self.files, self.checks, ["apply", token], self.release), "CHANGED")
        self.assertEqual(self.snapshot_tree(), before)
        token = self.init_plan().split(":")[1]
        self.put(SOURCE, VERSIONS[0][1][SVC] + b"# concurrent\n")
        before = self.snapshot_tree()
        self.assertEqual(self.u.run(self.files, self.checks, ["apply", token], self.release), "CHANGED")
        self.assertEqual(self.snapshot_tree(), before)

    def test_init_rollback_after_publication(self):
        for branch in (None, "main"):
            with self.subTest(branch=branch):
                self.reset_repository(branch, index_mode=0o644 if branch else None)
                plan = self.init_plan()
                before = self.snapshot_tree(identities=False)

                def fail():
                    self.assertTrue((self.root / self.u._STABLE).is_file())
                    self.assertTrue((self.root / GIT / "index").stat().st_size > 32)
                    raise RuntimeError("navigation")

                with patch.object(self.u, "navigation", side_effect=fail), \
                        self.assertRaisesRegex(RuntimeError, "navigation"):
                    self.update(plan)
                self.assertEqual(self.snapshot_tree(identities=False), before)

    def test_init_empty_repository_changed_after_confirmation(self):
        for leaf, data, reason in (("config", b"[core]\n\thooksPath = custom\n", "REPOSITORY"),
                                   ("HEAD", b"ref: refs/heads/master\n", "CHANGED"),
                                   ("index", None, "CHANGED"),
                                   ("refs/heads/other", self.tip, "REPOSITORY")):
            with self.subTest(leaf=leaf):
                self.reset_repository("main")
                token = self.init_plan().split(":")[1]
                if leaf == "index":
                    self.git("read-tree", "--empty")
                else:
                    self.put(GIT + leaf, data)
                before = self.snapshot_tree()
                status = transaction.UpgradeTests.call(self, "apply", token, code=2, release=self.release)
                self.assertEqual(status, reason)
                self.assertEqual(self.snapshot_tree(), before)

    def check_init_foreign_repository(self, *, replace):
        git = self.reset_repository()
        token = self.init_plan().split(":")[1]
        pending = self.root / "etc" / self.u.PENDING
        observed = {}

        def change():
            # 导航发生在 .git 已发布、业务文件已交换而系统 Bundle 尚未发布时。
            self.assertTrue((git / "index").is_file())
            if replace:
                # 替换件字节与权限完全相同，仅 inode 改变，不应凭内容相同撤回。
                moved = git.rename(self.root / "moved")
                shutil.copytree(moved, git)
                marker = moved / "personal"
            else:
                marker = git / "personal"
            marker.write_bytes(b"foreign")
            observed.update(marker=marker, inode=marker.stat().st_ino, repo=git.stat().st_ino,
                            pending=pending.read_bytes())

        with patch.object(self.u, "navigation", side_effect=change) as hook:
            result = self.u.run(self.files, self.checks, ["apply", token], self.release)
            hook.assert_called_once()
        self.assertEqual(result, "ROLLBACK_FAILED")
        self.assertEqual(git.stat().st_ino, observed["repo"])
        self.assertEqual(observed["marker"].stat().st_ino, observed["inode"])
        self.assertEqual(observed["marker"].read_bytes(), b"foreign")
        self.assertEqual(pending.read_bytes(), observed["pending"])
        self.assert_init_refused("PENDING")

    def test_init_rollback_retains_foreign_file(self):
        self.check_init_foreign_repository(replace=False)

    def test_init_rollback_retains_replacement_repository(self):
        self.check_init_foreign_repository(replace=True)

    def fail_published_navigation(self):
        self.assertTrue((self.root / self.u._STABLE).is_file())
        self.assertTrue((self.root / "etc" / self.u.PENDING).is_file())
        raise RuntimeError("navigation")

    def interrupt_init(self, path, *, resume=False, rollback=False):
        plan = self.init_plan(resume=resume)
        rename = self.u.rename

        def stop(src, name, dst, target, flags):
            rename(src, name, dst, target, flags)
            # 回滚时原业务文件是交换的来源，而不是目标。
            fd, leaf = (src, name) if rollback else (dst, target)
            if Path(os.readlink(f"/proc/self/fd/{fd}")) / leaf == self.root / path:
                os._exit(73)

        pid = os.fork()
        if not pid:
            try:
                hook = (patch.object(self.u, "rename", side_effect=stop) if path else
                        patch.object(self.u, "remove_pending", side_effect=lambda *_: os._exit(73)))
                with hook:
                    if rollback:
                        with patch.object(self.u, "navigation", side_effect=self.fail_published_navigation):
                            self.update(plan)
                    else:
                        self.update(plan)
            finally:
                os._exit(74)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 73)
        self.assertTrue((self.root / "etc" / self.u.PENDING).is_file())
        if not path:
            self.assertEqual((self.root / self.u.OFFICIAL_BUNDLE).read_bytes(),
                             self.u.official_build(VERSIONS, VERSIONS[0][0]))

    def crash_init(self, path):
        self.interrupt_init(path)
        self.update(self.init_plan(resume=True))
        self.assert_initialized()

    def resume_with_prelocked_repository(self):
        pending = (self.root / "etc" / self.u.PENDING).read_bytes()
        private = self.root / "etc" / json.loads(pending)["init"]["stage"] / "repo"
        self.assertFalse((self.root / GIT).exists())
        self.assertTrue(private.is_dir())
        inode = private.stat().st_ino
        # 在 rename 返回后、获取锁逻辑可补锁前立即强退，核对当时已可见的完整锁集。
        self.interrupt_init(GIT.rstrip("/"), resume=True)
        self.assertEqual((self.root / GIT).stat().st_ino, inode)
        self.assertEqual((self.root / "etc" / self.u.PENDING).read_bytes(), pending)
        locks = set((self.root / GIT).rglob("*.lock"))
        self.assertEqual(locks, {self.root / path for path in self.u.INIT_LOCKS})
        expected = b"debian13-agent-upgrade-v1:" + hashlib.sha256(pending).hexdigest().encode() + b"\n"
        for lock in locks:
            self.assertEqual(lock.lstat().st_mode, stat.S_IFREG | 0o600)
            self.assertEqual(lock.read_bytes(), expected)
        self.update(self.init_plan(resume=True))
        self.assert_initialized()

    def test_init_interrupted_business_rollback_keeps_private_repository(self):
        self.reset_repository()
        old = (self.root / RC).read_bytes()
        self.interrupt_init(RC, rollback=True)
        self.assertEqual((self.root / RC).read_bytes(), old)
        self.assertEqual((self.root / SRC_RC).read_bytes(), self.files[SRC_RC][1])
        self.resume_with_prelocked_repository()

    def test_init_republish_after_resumed_navigation_failure(self):
        self.reset_repository()
        self.interrupt_init("etc/" + self.u.PENDING)
        plan = self.init_plan(resume=True)
        with patch.object(self.u, "navigation", side_effect=self.fail_published_navigation) as navigation, \
                self.assertRaisesRegex(RuntimeError, "navigation"):
            self.update(plan)
        navigation.assert_called_once()
        self.resume_with_prelocked_repository()

    def test_init_resume_after_git_rename(self):
        self.reset_repository()
        self.crash_init(GIT.rstrip("/"))

    def test_init_private_lock_rename_failure(self):
        self.reset_repository()
        rename = self.u.rename
        for moved in (False, True):
            with self.subTest(moved=moved):
                plan = self.init_plan()
                before = self.snapshot_tree(identities=False)

                def fail(src, name, dst, target, flags):
                    if target == "HEAD.lock":
                        if moved:
                            rename(src, name, dst, target, flags)
                        raise OSError("private lock")
                    rename(src, name, dst, target, flags)

                with patch.object(self.u, "rename", side_effect=fail), self.assertRaisesRegex(OSError, "private lock"):
                    self.update(plan)
                self.assertEqual(self.snapshot_tree(identities=False), before)

    def test_init_resume_after_pending_rename(self):
        self.reset_repository()
        self.crash_init("etc/" + self.u.PENDING)

    def test_init_resume_after_managed_file_rename(self):
        self.reset_repository()
        self.crash_init(ACTIVE)

    def test_init_resume_after_bundle_rename(self):
        self.reset_repository()
        self.crash_init(self.u.OFFICIAL_BUNDLE)

    def test_init_resume_after_index_rename(self):
        self.reset_repository("main")
        self.crash_init(GIT + "index")

    def test_init_resume_before_pending_cleanup(self):
        self.reset_repository("master", index_mode=0o644)
        self.crash_init(None)
        self.assertEqual(stat.S_IMODE((self.root / GIT / "index").stat().st_mode), 0o644)

    def test_old_to_latest_and_repeat(self):
        protected = [self.put("home/agent/" + name, b"personal", 0o600) for name in (
            ".config/debian13-agent/memory.json", ".paseo/config.json", ".p10k.zsh", ".local/bin/paseo-password",
            ".config/zsh/99.local.sh", ".local/share/chezmoi/dot_config/zsh/99.local.sh")]
        untouched = [self.root / name for name in self.files if name.startswith((ZSH, SRC_ZSH)) and
                     (self.root / name).exists()] + protected + [self.root / "home/agent/.zshenv"]
        before = [p.stat().st_ino for p in untouched]
        plan = self.probe()
        self.assertEqual(plan.split(":")[2:], ["41", VERSIONS[0][0], VERSIONS[-1][0], "0", "0", "0"])
        self.update(plan)
        self.assertTrue(self.probe().startswith("CURRENT:"))
        for path, (_, data, mode, _) in self.files.items():
            self.assertEqual((self.root / path).read_bytes(), data)
            self.assertEqual((self.root / path).stat().st_mode & 0o777, mode)
        self.assertEqual(self.git("branch", "--show-current"), b"stable\n")
        for name in ("main", "stable"):
            self.assertEqual(self.git("rev-parse", name), self.tip)
        self.git("fsck", "--strict")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "latest").decode().splitlines(),
                         sorted(VERSIONS[-1][1]))
        self.assertEqual(self.git("show", "latest:" + SVC), VERSIONS[-1][1][SVC])
        for item in protected:
            self.assertEqual(item.read_bytes(), b"personal")
        self.assertEqual([p.stat().st_ino for p in untouched], before)
        self.assertFalse(list((self.root / "etc").glob(".debian13-upgrade-*")))

    def test_staged_unstaged_and_independent_active(self):
        base = VERSIONS[0][1][SVC]
        self.put(SOURCE, base + b"# staged\n")
        self.git("add", "--", SVC)
        index = (self.root / GIT / "index").read_bytes()
        self.put(SOURCE, base + b"# staged\n# private edit\n")
        self.put(ACTIVE, base.replace(b"45s", b"51s"))
        self.put(GIT + "config", b"[core]\n hooksPath=/invalid\n[filter \"test\"]\n clean=false\n")
        self.put(self.u.SOURCE + "/.gitattributes", b"* filter=test\n")
        self.put(GIT + "hooks/post-checkout", b"#!/bin/sh\nexit 1\n", 0o755)
        plan = self.probe()
        self.assertTrue(plan.endswith(":2:0:0"), plan)
        self.update(plan)
        self.assertEqual((self.root / GIT / "index").read_bytes(), index)
        self.assertEqual((self.root / SOURCE).read_bytes(), VERSIONS[-1][1][SVC] + b"# staged\n# private edit\n")
        self.assertEqual((self.root / ACTIVE).read_bytes(), VERSIONS[-1][1][SVC].replace(b"45s", b"51s"))
        self.assertTrue(self.probe().endswith(":0:2:0"))

    def test_split_conflicts_are_read_only(self):
        for path in (RC, SRC_RC, ZSH + "01.core.sh", SRC_ZSH + "50.aliases.sh"):
            file = self.root / path
            old = file.read_bytes() if file.exists() else None
            data = (old or b"") + b"\n# private customization\n"
            self.put(path, data)
            with self.assertRaisesRegex(self.u.Refused, "^MERGE:" + path + "$"):
                self.probe()
            self.assertEqual(file.read_bytes(), data)
            self.assertEqual((self.root / transaction.ROUTER).read_bytes(), b"custom-system")
            self.assertFalse((self.root / self.u._STABLE).exists())
            if old is None:
                file.unlink()
            else:
                file.write_bytes(old)
        defaults = json.loads((self.root / self.u._DEFAULTS).read_bytes())
        defaults[".zshrc"] = "0" * 64
        self.put(self.u._DEFAULTS, json.dumps(defaults).encode())
        with self.assertRaisesRegex(self.u.Refused, "BASELINE"):
            self.probe()

    def test_one_module_per_release_and_independent_edits(self):
        key = "dot_config/zsh/20.mise.sh"
        active, source = ZSH + "20.mise.sh", SRC_ZSH + "20.mise.sh"
        old = VERSIONS[-1][1][key]
        self.put(source, old + b"# staged\n")
        self.git("add", "--", key)
        index = (self.root / GIT / "index").read_bytes()
        self.put(source, old + b"# staged\n# source only\n")
        self.put(active, old + b"# active only\n")
        local = self.put(ZSH + "99.local.sh", b"personal", 0o600)
        self.update()
        self.assertEqual((self.root / GIT / "index").read_bytes(), index)
        unchanged = [self.root / p for p in self.files if p not in (active, source)] + [local]
        before = [(p.stat().st_ino, p.stat().st_ctime_ns) for p in unchanged]
        versions = VERSIONS
        for n in (1, 2):
            new = b"# official %d\n" % n + old
            versions += ((str(n) * 40, {**versions[-1][1], key: new}),)
            self.release = (versions, self.u.official_build(versions), LEGACY)
            for p in (active, source):
                self.files[p] = None, new, 0o644, 1000
            plan = self.u.plan(self.files, self.checks, self.release)
            self.assertEqual(set(plan.changes) & self.files.keys(), {active, source})
            self.assertTrue(plan.notes.endswith(":2:0:0"))
            self.update()
            self.assertEqual((self.root / active).read_bytes(), new + b"# active only\n")
            self.assertEqual((self.root / source).read_bytes(), new + b"# staged\n# source only\n")
            self.assertEqual((self.root / GIT / "index").read_bytes(), index)
            self.assertEqual(self.git("show", "latest:" + key), new)
            self.assertTrue(self.probe().startswith("CURRENT:"))
        self.assertEqual(before, [(p.stat().st_ino, p.stat().st_ctime_ns) for p in unchanged])
        self.assertEqual(local.read_bytes(), b"personal")
        self.git("fsck", "--strict")

    def test_split_rollback_and_resume_order(self):
        rc = (self.root / RC).read_bytes()
        local = self.put(ZSH + "99.local.sh", b"# personal\n")
        inode = local.stat().st_ino
        rename = self.u.rename

        def fail(src, name, dst, target, flags):
            rename(src, name, dst, target, flags)
            if target == ".zshrc":
                self.assertTrue((self.root / (ZSH + "85.login.sh")).exists())
                raise RuntimeError

        with patch.object(self.u, "rename", side_effect=fail), self.assertRaises(RuntimeError):
            self.update()
        for path in (RC, SRC_RC):
            self.assertEqual((self.root / path).read_bytes(), rc)
        for folder in (SRC_ZSH, ZSH):
            self.assertFalse((self.root / (folder + "85.login.sh")).exists())
        plan = self.u.plan(self.files, self.checks, self.release)
        self.put("etc/" + self.u.PENDING, plan.record, 0o600)
        for path in plan.changes:
            if path == RC:
                break
            _, data, mode, _ = plan.files[path]
            self.put(path, data, mode)
        self.assertEqual((self.root / RC).read_bytes(), rc)
        self.assertEqual((self.root / SRC_RC).read_bytes(), self.files[SRC_RC][1])
        self.assertTrue(self.probe().endswith(":1"))
        self.update()
        self.assertEqual((self.root / RC).read_bytes(), self.files[RC][1])
        self.assertEqual((local.stat().st_ino, local.read_bytes()), (inode, b"# personal\n"))

    def test_overlapping_module_edit_blocks_both_layers_and_refs(self):
        self.update()
        key = "dot_config/zsh/01.core.sh"
        source, active = SRC_ZSH + "01.core.sh", ZSH + "01.core.sh"
        old = VERSIONS[-1][1][key]
        self.assertIn(b"HISTSIZE=2000", old)
        new = old.replace(b"HISTSIZE=2000", b"HISTSIZE=3000")
        versions = VERSIONS + (("a" * 40, {**VERSIONS[-1][1], key: new}),)
        self.release = versions, self.u.official_build(versions), LEGACY
        for path in (active, source):
            self.files[path] = None, new, 0o644, 1000
        self.put(source, old.replace(b"HISTSIZE=2000", b"HISTSIZE=5000"))
        paths = [self.root / p for p in (source, active, self.u._LATEST, self.u.OFFICIAL_BUNDLE, GIT + "index")]
        before = [(p.stat().st_ino, p.read_bytes()) for p in paths]
        with self.assertRaisesRegex(self.u.Refused, "^MERGE:" + source + "$"):
            self.probe()
        self.assertEqual(before, [(p.stat().st_ino, p.read_bytes()) for p in paths])
        self.assertFalse((self.root / (ZSH + "99.local.sh")).exists())
        self.assertFalse((self.root / (SRC_ZSH + "99.local.sh")).exists())

    def test_unchanged_module_rejects_existing_conflict_markers(self):
        for migrated in (False, True):
            if migrated:
                self.update()
            for folder in (ZSH, SRC_ZSH):
                path = folder + "20.mise.sh"
                file = self.root / path
                old = file.read_bytes()
                conflict = old + b"<<<<<<< HEAD\nlocal\n=======\nother\n>>>>>>> upstream\n"
                file.write_bytes(conflict)
                with self.assertRaisesRegex(self.u.Refused, "^MERGE:" + path + "$"):
                    self.probe()
                self.assertEqual(file.read_bytes(), conflict)
                file.write_bytes(old)

    def test_packed_refs_are_not_materialized_unnecessarily(self):
        self.update()
        self.git("pack-refs", "--all", "--prune")
        stable, latest = (self.root / p for p in (self.u._STABLE, self.u._LATEST))
        packed = self.root / self.u._PACKED
        before = packed.stat().st_ino, packed.read_bytes()
        self.assertFalse(stable.exists() or latest.exists())
        self.assertTrue(self.probe().startswith("CURRENT:"))
        # 同版本修复系统组件也不能重写已打包的分支；确认后出现遮蔽引用时要停止。
        self.put(transaction.ROUTER, b"custom-system")
        plan = self.u.plan(self.files, self.checks, self.release)
        self.assertEqual(list(plan.changes), [transaction.ROUTER])
        self.put(self.u._STABLE, self.tip, 0o600)
        with self.assertRaisesRegex(self.u.Refused, "CHANGED"):
            self.u.verify_guard(plan)
        stable.unlink()
        self.update()
        self.assertFalse(stable.exists() or latest.exists())
        key = "dot_config/zsh/50.aliases.sh"
        new = VERSIONS[-1][1][key] + b"# updated\n"
        versions = VERSIONS + (("b" * 40, {**VERSIONS[-1][1], key: new}),)
        self.release = versions, self.u.official_build(versions), LEGACY
        for p in (ZSH, SRC_ZSH):
            self.files[p + "50.aliases.sh"] = None, new, 0o644, 1000
        self.update()
        self.assertTrue(latest.exists())
        self.assertFalse(stable.exists())
        self.assertEqual(before, (packed.stat().st_ino, packed.read_bytes()))
        self.assertEqual(self.git("show", "latest:" + key), new)
        self.assertEqual(self.git("rev-parse", "stable"), self.tip)
        self.assertTrue(self.probe().startswith("CURRENT:"))
        self.git("fsck", "--strict")

    def test_cross_version_twice(self):
        self.release = (VERSIONS[:2], self.u.official_build(VERSIONS[:2]), LEGACY[:2])
        self.files = {p: spec for p, spec in self.files.items()
                      if not p.startswith((ZSH, SRC_ZSH)) and p not in (
                          RC, SRC_RC, "home/agent/.zshenv", self.u.SOURCE + "/dot_zshenv")}
        for key, data in VERSIONS[1][1].items():
            for path in (self.u.SOURCE + "/" + key, self.u.HOME + "/." + key[4:]):
                self.files[path] = None, data, 0o644, 1000
        self.update()
        self.put(ACTIVE, VERSIONS[1][1][SVC] + b"# keep\n")
        self.files, self.checks = PAYLOAD["manifest"]()
        self.release = (VERSIONS, BUNDLE, LEGACY)
        self.assertEqual((self.root / RC).read_bytes(), LEGACY[0][1]["dot_zshrc"])
        self.assertEqual(self.probe().split(":")[3:5], [VERSIONS[1][0], VERSIONS[-1][0]])
        self.update()
        self.assertEqual(self.u.official_verify((self.root / self.u.OFFICIAL_BUNDLE).read_bytes(), VERSIONS),
                         (VERSIONS[-1][0], VERSIONS[1][0]))
        self.assertEqual((self.root / RC).read_bytes(), self.files[RC][1])
        self.assertEqual(self.git("show", "latest:dot_config/just/justfile"), self.files[transaction.USER][1])
        self.assertTrue((self.root / ACTIVE).read_bytes().endswith(b"# keep\n"))
        self.git("fsck", "--strict")

    def test_intermediate_factory_and_new_install(self):
        self.factory(1)
        self.assertEqual(self.probe().split(":")[3], VERSIONS[1][0])
        self.factory(-1)
        self.put(self.u.OFFICIAL_BUNDLE, BUNDLE)
        self.git("branch", "-m", "stable")
        oid, name, pack, idx = self.u.official_pack(VERSIONS)
        self.put(self.u._LATEST, oid.encode() + b"\n", 0o600)
        for suffix, data in ((".pack", pack), (".idx", idx)):
            self.put(GIT + "objects/pack/" + name + suffix, data, 0o400)
        self.update()
        self.assertTrue(self.probe().startswith("CURRENT:"))
        self.git("fsck", "--strict")

    def test_branch_and_metadata_conflicts(self):
        for name, data in (("refs/heads/latest", self.tip), ("refs/heads/stable", self.tip),
                           ("refs/heads/latest", b""), ("refs/heads/stable", b""),
                           ("packed-refs", self.tip.strip() + b" refs/heads/latest\n"),
                           ("MERGE_HEAD", self.tip), ("index.lock", b"")):
            target = self.put(GIT + name, data)
            with self.assertRaisesRegex(self.u.Refused, "BRANCH"):
                self.probe()
            target.unlink()
        self.put(self.u._HEAD, self.tip)
        with self.assertRaisesRegex(self.u.Refused, "BRANCH"):
            self.probe()

    def test_unmerged_index_without_merge_head(self):
        for version in ("2", "3", "4"):
            self.git("update-index", "--index-version=" + version)
            self.assertTrue(self.probe().startswith("PLAN:"))
        self.git("update-index", "--split-index")
        self.assertTrue(self.probe().startswith("PLAN:"))
        self.git("update-index", "--no-split-index")
        oid = self.git("rev-parse", "HEAD:" + SVC).strip()
        entries = b"".join(b"100644 %s %d\t%s\n" % (oid, stage, SVC.encode()) for stage in (1, 2, 3))
        RUN(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "update-index", "--index-info"],
            input=entries, check=True, cwd=self.root / self.u.SOURCE,
            env={"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertTrue(self.git("ls-files", "-u"))
        self.assertFalse((self.root / GIT / "MERGE_HEAD").exists())
        with self.assertRaisesRegex(self.u.Refused, "BRANCH"):
            self.probe()

    def test_duplicate_recipes_and_conflict_markers(self):
        old = VERSIONS[0][1]["dot_config/just/justfile"]
        for addition in (b"memory:\n    @echo custom\n", b"<<<<<<< local\n=======\n>>>>>>> other\n"):
            data = old.replace(b"agent-password:\n", addition + b"\nagent-password:\n")
            self.put(transaction.USER, data)
            with self.assertRaisesRegex(self.u.Refused, "MERGE:"):
                self.probe()
            self.assertEqual((self.root / transaction.USER).read_bytes(), data)

    def test_bad_baseline_conflicting_edits_and_missing_dependencies(self):
        for path, data, reason in (
                (self.u._DEFAULTS, b"{}", "BASELINE"), (self.u.OFFICIAL_BUNDLE, BUNDLE[:-1], "BASELINE"),
                (SOURCE, b"private\0payload\n", "MERGE:" + SOURCE),
                (ACTIVE, b"[Unit]\n# private\n", "MERGE:" + ACTIVE),
                (self.u.HOME + "/.config/systemd/user/agentapps.slice", b"other", "MERGE:"),
                (next(iter(self.checks)), b"pass", "DEPENDENCY:")):
            target = self.root / path
            old = target.read_bytes() if target.exists() else None
            self.put(path, data)
            with self.assertRaisesRegex(self.u.Refused, reason) as raised:
                self.probe()
            self.assertNotIn("private", str(raised.exception))
            self.assertEqual(target.read_bytes(), data)
            target.unlink() if old is None else target.write_bytes(old)
        self.release = (VERSIONS, BUNDLE + b"x", LEGACY)
        with self.assertRaisesRegex(self.u.Refused, "BASELINE"):
            self.probe()

    def test_rollback_after_latest_and_resume_merged_file(self):
        self.put(ACTIVE, VERSIONS[0][1][SVC] + b"# only once\n")
        with patch.object(self.u, "navigation", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.update()
        self.assertEqual((self.root / transaction.ROUTER).read_bytes(), b"custom-system")
        self.assertFalse((self.root / self.u._STABLE).exists())
        self.assertFalse((self.root / self.u._LATEST).exists())
        self.assertEqual(self.git("branch", "--show-current"), b"main\n")
        plan = self.u.plan(self.files, self.checks, self.release)
        self.put("etc/" + self.u.PENDING, plan.record, 0o600)
        for path in plan.changes:
            _, data, mode, _ = plan.files[path]
            self.put(path, data, mode)
            if path == ACTIVE:
                break
        self.assertTrue(self.probe().endswith(":1:0:1"))
        self.update()
        self.assertEqual((self.root / ACTIVE).read_bytes().count(b"# only once"), 1)
        self.assertTrue(self.probe().startswith("CURRENT:"))
