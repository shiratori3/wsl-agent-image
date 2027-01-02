"""不启动 mkosi、APT 或客体：以合成原件验证工作包、摘要交接与拒绝分支。"""

import configparser
import importlib.util
import io
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mkosi_build", ROOT / "lib/mkosi_build.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)
N = runpy.run_path(str(ROOT / "lib/native_inputs.py"))


class RecipeTests(unittest.TestCase):
    def test_empty_ssh_skeleton_both_phases(self):
        script = (ROOT / "lib/mkosi-finalize.chroot").read_text()
        guard = script.split("if [[ -e /root/.ssh", 1)
        self.assertGreater(guard[0].rfind("\nfi\n"), guard[0].index("disable docker.service"))
        # 仅执行针对临时目录的同一段守卫，不运行 chroot、mkosi 或系统安装。
        code = "if [[ -e /root/.ssh" + guard[1].split("\nfi\n", 1)[0] + "\nfi\n"
        code = code.replace("/root", '"$1"').replace("0:0:700", f"{os.getuid()}:{os.getgid()}:700")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ssh = root / ".ssh"

            def run():
                return subprocess.run(["/bin/bash", "-ec", code, "guard", tmp], env={"PATH": "/usr/bin:/bin"},
                                      capture_output=True, timeout=5).returncode

            self.assertEqual(run(), 0)
            ssh.mkdir(mode=0o700)
            (ssh / "fixture").write_bytes(b"keep")
            self.assertNotEqual(run(), 0)
            self.assertEqual((ssh / "fixture").read_bytes(), b"keep")
            (ssh / "fixture").unlink()
            ssh.chmod(0o755)
            self.assertNotEqual(run(), 0)
            ssh.chmod(0o700)
            self.assertEqual(run(), 0)
            self.assertFalse(ssh.exists())
            ssh.symlink_to(root)
            self.assertNotEqual(run(), 0)
            self.assertTrue(ssh.is_symlink())

    def test_v26(self):
        config = configparser.ConfigParser()
        config.read_string(M.config("baseline").decode())
        self.assertEqual(config["Config"]["MinimumVersion"], "26")
        self.assertEqual(config["Distribution"]["Architecture"], "x86-64")
        self.assertEqual(config["Distribution"]["Release"], "trixie")
        self.assertEqual(config["Output"]["Format"], "tar")
        self.assertEqual(config["Content"]["BaseTrees"], "base.tar.gz")
        self.assertEqual(config["Content"]["FinalizeScripts"], "finalize.chroot")
        self.assertEqual(config["Build"]["BuildSources"], "payload:job")
        self.assertEqual(config["Build"]["CacheOnly"], "always")
        self.assertFalse(config["Build"].getboolean("WithNetwork"))
        self.assertFalse(config["Build"].getboolean("Incremental"))
        self.assertFalse(config["Content"].getboolean("CleanPackageMetadata"))
        self.assertFalse({"packages", "preparescripts", "postinstallationscripts"} & config["Content"].keys())
        script = (ROOT / "lib/mkosi-finalize.chroot").read_text()
        for text in ("! / -ef /proc/1/root", "env -i", "SYSTEMD_OFFLINE=1", '"$work/base.sh" --chroot "$phase"',
                     "apt-mark", "/proc/self/mountinfo", "disable docker.service docker.socket containerd.service"):
            self.assertIn(text, script)
        self.assertNotIn("apt-get", script)
        self.assertNotIn("--namespace", script)

    def test_independent_recipe(self):
        baseline, core = (M.recipe(stage)[0] for stage in ("baseline", "core"))
        docker = runpy.run_path(str(ROOT / "lib/seed_oci.py"))["recipe"](M.DISTRO)
        self.assertEqual(len({docker, M.PLAN["digest"](baseline), M.PLAN["digest"](core)}), 3)
        self.assertEqual((baseline["phase"], core["phase"]), ("baseline", "restore"))
        self.assertEqual(set(M.deb_names()), baseline["cache"].keys() - {N["BASE"]})
        self.assertEqual(len(set(M.deb_names().values())), 125)
        self.assertNotIn("lib/native_probe.py", baseline["sources"])
        self.assertNotIn("lib/mkosi_core.py", baseline["sources"])
        self.assertNotIn("lib/mkosi_git.py", baseline["sources"])
        self.assertIn("lib/mkosi_git.py", core["sources"])
        self.assertTrue({"lib/delivery_docs.py", "lib/upgrade_payload.py"}.isdisjoint(core["sources"]))
        self.assertNotIn("handoff.md", core["sources"])
        self.assertEqual(len(core["cache"]), 21)

    def test_source_required(self):
        args = ["core", "--output", "unused", "--baseline", "base", "--baseline-sha256", "a" * 64,
                "--zinit-sha256", "b" * 64, "--p10k-sha256", "c" * 64]
        with patch("sys.stderr", new_callable=io.StringIO) as err, patch.object(M, "prepare") as prepare:
            with self.assertRaises(SystemExit):
                M.main(args)
            self.assertIn("--bundle-source", err.getvalue())
            prepare.assert_not_called()
            with patch.dict(M.PLAN, ordinary_user=lambda: None), patch("sys.stdout", new_callable=io.StringIO):
                M.main(args + ["--bundle-source", "source"])
            self.assertEqual(prepare.call_args.kwargs["bundle_source"], Path("source"))
            self.assertEqual(set(prepare.call_args.kwargs["pins"].values()), {"b" * 64, "c" * 64})

    def test_disabled(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch.object(M, "prepare") as prepare:
            with self.assertRaisesRegex(ValueError, "Ubuntu"):
                M.main(["--distro", "ubuntu-24.04", "baseline", "--output", "unused"])
            with patch("os.geteuid", return_value=0), self.assertRaises(ValueError):
                M.main(["baseline", "--output", "unused"])
            prepare.assert_not_called()


@unittest.skipUnless(hasattr(os, "memfd_create") and os.getuid() and os.getgid(), "需普通用户和 memfd")
class TransferTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache, self.job = self.root / "cache", self.root / "job"
        self.out, self.archive = self.root / "accepted", self.root / "candidate.tar.gz"
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.enterContext(patch.dict(M.PLAN, CACHE=self.cache))
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            archive.addfile(tarfile.TarInfo("fixture"))
        self.base = {N["BASE"]: stream.getvalue(), "system/docker.asc": b"key", "system/digest.deb": b"deb"}
        self.core = {"apps/mise": b"app"}
        self.pins = {key: M.sha(commit.encode()) for key, commit in N["bundles"]().items()}
        self.source = self.root / "source"
        self.source.mkdir(mode=0o700)
        for key, commit in N["bundles"]().items():
            path = self.source / Path(key).name
            path.write_bytes(commit.encode())
            path.chmod(0o600)
        for key, data in (self.base | self.core).items():
            path = self.cache / key
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_bytes(data)
            path.chmod(0o600)
        self.enterContext(patch.object(M, "deb_names", return_value={
            "system/digest.deb": "system/sample.deb", "system/docker.asc": "system/docker.asc"}))
        real = runpy.run_path
        self.inspect = Mock()
        git = real(str(ROOT / "lib/mkosi_git.py"))
        self.enterContext(patch.dict(git["inspect_private"].__globals__, _inspect=self.inspect))

        def inventory(stage):
            return {k: M.sha(v) for k, v in (self.base if stage == "baseline" else self.core).items()}

        def core(raw, inputs, pins):
            self.assertEqual(self.inspect.call_count, 2)
            self.assertEqual(set(pins), set(self.pins))
            self.assertEqual((raw / "apps/mise").read_bytes(), b"app")
            for name in pins:
                self.assertEqual(M.file_sha(raw / name), pins[name])
            (inputs / "components/licenses").mkdir(parents=True)
            app = real(str(ROOT / "lib/app_inputs.py"))["app"]
            names = {name for name, role in app.FILES.items() if role in app.selected_roles("core")}
            for name in names | {"SHA256SUMS", "components/chezmoi", "components/licenses/chezmoi.LICENSE"}:
                (inputs / name).write_bytes(b"fixture")

        def load(path, **kwargs):
            if path.endswith("/native_inputs.py"):
                return N | {"inventory": inventory, "BASE_SHA256": M.sha(self.base[N["BASE"]])}
            if path.endswith("/base_audit.py"):
                return {"inspect_base": lambda p, d, target: self.assertEqual(M.file_sha(p), d)}
            if path.endswith("/mkosi_core.py"):
                return real(path) | {"prepare": core}
            if path.endswith("/mkosi_git.py"):
                return git
            if path.endswith("/baseline.py"):
                return {"check_archive": lambda f, d, target: self.assertEqual(M.sha(f.read()), d)}
            return real(path, **kwargs)

        self.enterContext(patch.object(runpy, "run_path", side_effect=load))

    def candidate(self, *, flat=False, xattr=False):
        with tarfile.open(self.archive, "w:gz") as t:
            for name, uid in (("root", 0), ("system", 998)):
                item = tarfile.TarInfo(name)
                item.uid = item.gid = 0 if flat else uid
                if xattr:
                    item.pax_headers = {"SCHILY.xattr.security.capability": "fixture"}
                t.addfile(item, io.BytesIO())
        self.archive.chmod(0o600)
        return M.file_sha(self.archive)

    def test_roundtrip(self):
        digest = M.prepare("baseline", self.job)
        self.assertEqual(M.check(self.job, digest), "baseline")
        self.assertEqual((self.job / "base.tar.gz").read_bytes(), self.base[N["BASE"]])
        self.assertEqual((self.job / "payload/inputs/system/sample.deb").read_bytes(), b"deb")
        self.assertFalse((self.job / "payload/build/lib/team.py").exists())
        output_sha = M.accept(self.job, digest, self.archive, self.candidate(), "a" * 64, self.out)
        self.assertEqual({p.name for p in self.out.iterdir()}, {M.RESULT, "baseline.tar.gz"})
        dest = self.root / "core"
        core_sha = M.prepare("core", dest, baseline=self.out, baseline_sha=output_sha, pins=self.pins,
                             bundle_source=self.source)
        self.assertFalse(any((self.cache / key).exists() for key in self.pins))
        self.assertEqual(M.check(dest, core_sha), "core")
        self.assertEqual((dest / "payload/phase").read_text(), "restore\n")
        self.assertFalse((dest / "payload/inputs/system").exists())
        self.assertTrue((dest / "payload/build/provision-apps.sh").is_file())
        self.assertEqual(M.file_sha(dest / "base.tar.gz"), M.file_sha(self.archive))
        meta = M.record(dest / M.JOB, core_sha)
        self.assertEqual(meta["bundle_sha256"], self.pins)
        self.assertEqual(meta["baseline_sha256"], output_sha)
        self.assertEqual(meta["baseline_result"], M.record(self.out / M.RESULT, output_sha))
        (dest / "base.tar.gz").write_bytes(b"other")
        meta["files"]["base.tar.gz"] = M.sha(b"other")
        (dest / M.JOB).write_bytes(M.PLAN["encode"](meta))
        with self.assertRaisesRegex(ValueError, "Core 所用基线归档不符"):
            M.check(dest, M.PLAN["digest"](meta))

    def test_official_tree_xattr(self):
        self.candidate(xattr=True)
        self.base[N["BASE"]] = self.archive.read_bytes()
        (self.cache / N["BASE"]).write_bytes(self.base[N["BASE"]])
        with self.assertRaisesRegex(ValueError, "扩展属性"):
            M.prepare("baseline", self.job)
        self.assertFalse(self.job.exists())

    def test_drift(self):
        digest = M.prepare("baseline", self.job)
        with self.assertRaises(ValueError):
            M.prepare("baseline", self.job)
        with self.assertRaises(ValueError):
            M.check(self.job, "0" * 64)
        for name in ("mkosi.local.conf", "mkosi.configure", "mkosi.conf.d"):
            item = self.job / name
            item.mkdir()
            with self.assertRaises(ValueError):
                M.check(self.job, digest)
            item.rmdir()
        (self.job / "finalize.chroot").chmod(0o644)
        with self.assertRaises(ValueError):
            M.check(self.job, digest)
        (self.job / "finalize.chroot").chmod(0o755)
        (self.job / "mkosi.conf").write_text("WithNetwork=yes\n")
        with self.assertRaises(ValueError):
            M.check(self.job, digest)

    def test_reject_bad_inputs_and_clean(self):
        (self.cache / "system/digest.deb").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            M.prepare("baseline", self.job)
        self.assertEqual(set(self.root.iterdir()), {self.cache, self.source})
        for pins in ({}, {**self.pins, "extra": "a" * 64}, dict.fromkeys(self.pins, "0" * 64)):
            with self.assertRaises(ValueError), M.PLAN["snapshot"](self.cache, {}, bundle_pins=pins,
                                                                  bundle_source=self.source):
                self.fail()
        with self.assertRaises(ValueError), M.PLAN["snapshot"](self.cache, self.pins):
            self.fail()

    def test_no_bundle_fallback(self):
        dest = self.root / "core"
        options = dict(baseline=self.out, baseline_sha="a" * 64, pins=self.pins)
        for key in self.pins:
            path = self.cache / key
            path.write_bytes((self.source / path.name).read_bytes())
            path.chmod(0o600)
        with patch.object(M, "restore", return_value={}):
            with self.assertRaisesRegex(ValueError, "--bundle-source"):
                M.prepare("core", dest, **options)
            with self.assertRaises(ValueError):
                M.prepare("core", dest, bundle_source=self.cache / "apps", **options)
            leaf = self.source / Path(next(iter(self.pins))).name
            original = leaf.read_bytes()
            leaf.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                M.prepare("core", dest, bundle_source=self.source, **options)
            self.inspect.assert_not_called()
            leaf.write_bytes(original)
            self.inspect.side_effect = ValueError("上游根树不符")
            with self.assertRaisesRegex(ValueError, "上游根树不符"):
                M.prepare("core", dest, bundle_source=self.source, **options)
            self.assertFalse(dest.exists())

    def test_no_lossy_restore_or_cross_backend(self):
        digest = M.prepare("baseline", self.job)
        for options in ({"flat": True}, {"xattr": True}):
            with self.assertRaises(ValueError):
                M.accept(self.job, digest, self.archive, self.candidate(**options), "a" * 64, self.out)
            self.assertFalse(self.out.exists())
        valid = M.accept(self.job, digest, self.archive, self.candidate(), "a" * 64, self.out)
        with self.assertRaises(ValueError):
            M.restore(self.out, "0" * 64, self.root / "copy")
        meta = M.record(self.out / M.RESULT, valid)
        for field, value in (("distro", "ubuntu-24.04"), ("stage", "core"), ("recipe", "0" * 64)):
            raw = M.PLAN["encode"](meta | {field: value})
            (self.out / M.RESULT).write_bytes(raw)
            with self.assertRaises(ValueError):
                M.restore(self.out, M.sha(raw), self.root / "copy")
        (self.out / "baseline.json").touch()
        with self.assertRaises(ValueError):
            M.restore(self.out, valid, self.root / "copy")

    def test_core_requires_locked_image_verification(self):
        digest = self.candidate()
        with patch.object(runpy, "run_path") as loader:
            with self.assertRaisesRegex(ValueError, "Core 归档摘要"):
                M.verify_archive("core", self.archive, "0" * 64)
            loader.assert_not_called()
            M.verify_archive("core", self.archive, digest)
            loader.assert_called_once_with(str(ROOT / "image.py"),
                                           init_globals={"DISTRO": "debian-13", "PROFILE": "core"})
            verify = loader.return_value["verify_image"]
            verify.assert_called_once_with(self.archive, locked=True)
            verify.side_effect = ValueError("已初始化")
            with self.assertRaisesRegex(ValueError, "已初始化"):
                M.verify_archive("core", self.archive, digest)
