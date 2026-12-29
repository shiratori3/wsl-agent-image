"""离线验证锁定系统基线；命名空间、系统装包与应用步骤均使用替身。"""

import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
DEBIAN, UBUNTU = "debian-13", "ubuntu-24.04"
TARGETS = runpy.run_path(str(PROJECT / "lib/targets.py"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


class BaselineTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="baseline.")))
        self.repo = self.work / "repo"
        for name in ("build.sh", "lib/base.sh", "lib/reproduce.sh", "lib/baseline.py", "lib/targets.py",
                     "lib/base_audit.py", "lib/system.lock", "lib/system.ubuntu-24.04.lock",
                     "assets/base/debian.sources", "assets/base/ubuntu.sources", "assets/base/policy-rc.d"):
            path = self.repo / name
            path.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(PROJECT / name, path)
        (self.repo / "assets/apps").mkdir()
        (self.repo / "lib/provision-apps.sh").touch()
        targets = self.repo / "lib/targets.py"
        targets.write_text(targets.read_text().replace(TARGETS["target"](DEBIAN)["docker_key"], sha(b"fixture")))
        self.script = self.repo / "build.sh"
        self.layer = runpy.run_path(str(self.repo / "lib/baseline.py"))
        self.root = self.work / "tree"
        self.out = self.work / "baseline dir"
        self.archive = self.out / "system.tar.gz"
        self.meta = self.out / "baseline.json"
        self.result = self.work / "result"

    def fixture(self, distro=DEBIAN):
        spec = TARGETS["target"](distro)
        for name in ("etc", "usr/lib", "dev", "proc", "run", "tmp", "var/lib/dpkg", "var/lib/dbus"):
            (self.root / name).mkdir(parents=True)
        (self.root / "etc/machine-id").touch()
        (self.root / "etc/apt/keyrings").mkdir(parents=True)
        (self.root / "etc/apt/keyrings/docker.asc").write_bytes(b"fixture")
        (self.root / "etc/os-release").symlink_to("../usr/lib/os-release")
        (self.root / "var/lib/dbus/machine-id").symlink_to("/etc/machine-id")
        (self.root / "usr/lib/os-release").write_text(
            "ID={id}\nVERSION_ID={version}\nVERSION_CODENAME={codename}\n".format(**spec))
        (self.root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
        (self.root / "etc/group").write_text("root:x:0:\n")
        (self.root / "etc/shadow").write_text("root:!:123:0:99999:7:::\n")
        rows = []
        for row in TARGETS["system_lock"](distro):
            name, version, arch = row.split()[:3]
            rows.append(f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nStatus: install ok installed\n")
        (self.root / "var/lib/dpkg/status").write_text("\n".join(rows))
        if distro == UBUNTU:
            tools = {}
            for name, (_, mode) in runpy.run_path(str(PROJECT / "lib/noble_tools.py"))["files"]().items():
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
                path.chmod(mode)
                tools[name] = sha(path.read_bytes()), mode
            (self.repo / "lib/noble_tools.py").write_text(f"def files(): return {tools!r}\n")

    def build(self, *args, failure=False):
        result = subprocess.run(["bash", "-c", r'''
source "$1"; shift
require_host() { :; }
unshare() {
  shift 7
  [[ "$7" == restore || "$7" == baseline || "$7" == locked ]] || return 77
  echo "$7 $AGENT_PROFILE"
  [[ "$7" != restore || ! -e "$4/etc/resolv.conf" ]]
}
main "$@"
''', "test", self.script, *args], cwd=self.work, capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin", "AGENT_PROFILE": "polluted", "LANG": "C.UTF-8"}, timeout=15)
        self.assertEqual(result.returncode == 0, not failure, result.stdout + result.stderr)
        self.assertFalse(list(self.work.glob(".debian13-agent-build.*")))
        return result

    def verify(self, digest, distro=DEBIAN, *, failure=False):
        return self.build("--distro", distro, "--verify-baseline", self.out, "--baseline-sha256", digest,
                          failure=failure)

    def restore(self, digest, distro=DEBIAN, *, failure=False, extra=()):
        return self.build("--distro", distro, "--profile", "core", "--baseline", self.out,
                          "--baseline-sha256", digest, "--locked-system", "--inputs", self.work,
                          "--rootfs", self.result, *extra, failure=failure)

    def repack(self, distro):
        self.out.mkdir(exist_ok=True)
        subprocess.run(["tar", "--owner=0", "--group=0", "-czf", self.archive, "-C", self.root, "."], check=True)
        self.meta.write_bytes(self.layer["manifest"](distro, sha(self.archive.read_bytes())))
        return sha(self.meta.read_bytes())

    def test_debian_build_verify_restore_private_snapshot(self):
        self.fixture()
        (self.root / "root/.ssh").mkdir(mode=0o700, parents=True)
        base = self.work / "base.wsl"
        with tarfile.open(base, "w:gz") as archive:
            archive.add(self.root, arcname=".")
        digest = sha(base.read_bytes())
        self.script.write_text(self.script.read_text().replace(
            "5ec7dc68216e75d1d4d4761474e99d8461a98d316537110314b137122a879e0f", digest))
        direct = self.build("--profile", "agent", "--base", base, "--base-sha256", digest,
                            "--locked-system", "--inputs", self.work, "--rootfs", self.work / "direct")
        self.assertIn("locked agent\n", direct.stdout)
        result = self.build("--locked-baseline", "--base", base, "--base-sha256", digest,
                            "--inputs", self.work, "--rootfs", self.out)
        self.assertIn("baseline full\n", result.stdout)
        digest = sha(self.meta.read_bytes())
        self.assertIn("BASELINE_SHA256=" + digest, result.stdout)
        base.unlink()
        self.verify(digest)
        self.verify(digest, UBUNTU, failure=True)
        self.assertIn("restore core\n", self.restore(digest).stdout)
        self.assertFalse(os.path.lexists(self.result / "root/.ssh"))
        self.assertEqual(os.readlink(self.result / "etc/os-release"), "../usr/lib/os-release")
        copy = self.work / "snapshot"
        self.layer["verify"](DEBIAN, self.out, digest, snapshot=copy)
        original = copy.read_bytes()
        self.archive.write_bytes(b"changed")
        self.assertEqual(copy.read_bytes(), original)

    def test_ssh_skeleton_rejects_nonempty_link_and_unknown_mode(self):
        self.fixture()
        ssh = self.root / "root/.ssh"
        ssh.mkdir(mode=0o700, parents=True)
        (ssh / "fixture").touch()
        with self.assertRaises(OSError):
            self.layer["create"](DEBIAN, self.root, self.out)
        self.assertTrue((ssh / "fixture").is_file())
        ssh.rename(self.work / "other")
        ssh.symlink_to(self.work / "other")
        with self.assertRaises(ValueError):
            self.layer["create"](DEBIAN, self.root, self.out)
        ssh.unlink()
        ssh.mkdir(mode=0o755)
        ssh.chmod(0o755)
        with self.assertRaises(ValueError):
            self.layer["create"](DEBIAN, self.root, self.out)
        self.assertFalse(self.out.exists())
        self.assertTrue((self.work / "other/fixture").is_file())
        self.verify(self.repack(DEBIAN), failure=True)

    def test_restore_preserves_file_metadata_and_hard_links(self):
        self.fixture()
        path = self.root / "etc/example"
        path.write_bytes(b"fixture")
        path.chmod(0o640)
        os.link(path, self.root / "etc/alias")
        os.setxattr(path, "user.baseline", b"fixture")
        digest = self.layer["create"](DEBIAN, self.root, self.out)
        self.restore(digest)
        copy = self.result / "etc/example"
        self.assertTrue(copy.samefile(self.result / "etc/alias"))
        self.assertEqual(os.getxattr(copy, "user.baseline"), b"fixture")
        self.assertEqual((copy.stat().st_mode, copy.stat().st_uid, copy.stat().st_gid),
                         (path.stat().st_mode, path.stat().st_uid, path.stat().st_gid))

    def test_noble_tools_and_lock(self):
        self.fixture(UBUNTU)
        digest = self.repack(UBUNTU)
        self.verify(digest, UBUNTU)
        self.assertIn("restore core\n", self.restore(digest, UBUNTU).stdout)
        self.verify(digest, failure=True)
        (self.root / "usr/bin/dust").write_text("changed")
        self.assertIn("Ubuntu 工具", self.verify(self.repack(UBUNTU), UBUNTU, failure=True).stderr)

    def test_no_implicit_digest_no_cache_mix_or_links(self):
        self.fixture()
        digest = self.repack(DEBIAN)
        self.build("--verify-baseline", self.out, failure=True)
        self.build("--baseline", self.out, "--reproduce", self.result, failure=True)
        self.restore("0" * 64, failure=True)
        for extra in (("--system-cache", self.work), ("--base", "x.wsl", "--base-sha256", "0" * 64)):
            self.restore(digest, failure=True, extra=extra)
        for item in (self.archive, self.meta, self.out):
            moved = item.rename(self.work / "moved")
            item.symlink_to(moved)
            self.verify(digest, failure=True)
            item.unlink()
            moved.rename(item)
        self.archive.write_bytes(b"changed")
        self.assertIn("归档 SHA-256", self.restore(digest, failure=True).stderr)
        self.assertFalse(self.result.exists())

    def test_recipe_binding_and_dirty_archives_even_with_fresh_digest(self):
        self.fixture()
        digest = self.repack(DEBIAN)
        for name in ("lib/base.sh", "lib/system.lock", "lib/reproduce.sh", "assets/base/debian.sources"):
            path = self.repo / name
            original = path.read_text()
            path.write_text(original.replace("@sha256:", "@sha256:f") if name.endswith("reproduce.sh")
                            else original + "\n")
            self.verify(digest, failure=True)
            path.write_text(original)
        for name in ("etc/debian13-agent-image", "home/agent", "var/lib/systemd/random-seed",
                     "etc/resolv.conf", "tmp/staging", "etc/ssh/ssh_host_ed25519_key"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            self.verify(self.repack(DEBIAN), failure=True)
            path.unlink()
        (self.root / "etc/machine-id").write_text("not empty")
        self.verify(self.repack(DEBIAN), failure=True)
        (self.root / "etc/machine-id").write_bytes(b"")
        (self.root / "var/lib/dpkg/status").write_text("")
        self.assertIn("系统锁", self.verify(self.repack(DEBIAN), failure=True).stderr)

    def test_unsafe_members(self):
        for name, kind, target in (("../bad", tarfile.REGTYPE, ""), ("/etc", tarfile.DIRTYPE, ""),
                                   ("./bad", tarfile.LNKTYPE, "../x"), ("./bad", tarfile.SYMTYPE, "../x"),
                                   ("./bad", tarfile.FIFOTYPE, ""), ("./bad", tarfile.SYMTYPE, "/etc")):
            path = self.work / "bad.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                for item, typ, link in ((".", tarfile.DIRTYPE, ""), (name, kind, target),
                                        ("./bad/child", tarfile.REGTYPE, "")):
                    info = tarfile.TarInfo(item)
                    info.type, info.linkname = typ, link
                    archive.addfile(info)
            with path.open("rb") as source, self.assertRaisesRegex(ValueError, "危险|链接|特殊文件"):
                self.layer["inspect_archive"](source, DEBIAN)

    def test_restore_chroot_rechecks_lock_without_installing(self):
        (self.work / "lib").mkdir()
        (self.work / "lib/team.py").write_text('import os; print("team", os.environ["AGENT_PROFILE"])\n')
        (self.work / "provision-apps.sh").write_text('echo apps "$AGENT_PROFILE"\n')
        for distro in (DEBIAN, UBUNTU):
            (self.work / TARGETS["target"](distro)["lock"]).write_text("fixture")
            result = subprocess.run(["bash", "-c", r'''
source "$1"; BUILD=$PWD
log() { :; }
check_base() { :; }
install_locked_system() { exit 91; }
apt-get() { exit 92; }
block_service_starts() { exit 93; }
verify_locked_system() { echo verified; }
check_system_packages() { echo packages; }
install_agent() { echo agent; }
prepare_wsl() { echo wsl; }
finalize_image() { echo final; }
in_chroot restore
''', "test", PROJECT / "lib/base.sh"], cwd=self.work, capture_output=True, text=True,
                env={"PATH": "/usr/bin:/bin", "AGENT_DISTRO": distro, "AGENT_PROFILE": "agent"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(),
                             ["verified", "packages", "agent", "wsl", "apps agent", "team agent", "final"])

    def test_binding_and_marker_agree_after_distro_render(self):
        template = (PROJECT / "assets/base/debian13-agent-bind-windows").read_bytes()
        source = self.work / "bind"
        target = self.work / "installed"
        (self.work / "etc").mkdir()
        for distro in (DEBIAN, UBUNTU):
            original = TARGETS["render"](template, distro)
            source.write_bytes(original)
            slug = TARGETS["target"](distro)["slug"]
            for profile in ("core", "agent", "full"):
                subprocess.run(["bash", "-c", r'''
source "$1"; BUILD=$PWD
install() {
  if [[ $1 == -D ]]; then shift 5; fi
  command install "$@"
}
prepare_image_identity() { :; }
install_windows_binding bind installed
write_image_identity etc dbus
''', "test", PROJECT / "lib/base.sh"], cwd=self.work, check=True,
                    env={"PATH": "/usr/bin:/bin", "AGENT_DISTRO": distro, "AGENT_PROFILE": profile})
                before = f"{slug}-v1".encode()
                after = before if profile == "full" else before + b"-" + profile.encode()
                self.assertEqual(source.read_bytes(), original)
                expected = original.replace(before, after)
                if profile != "full":
                    expected = expected.replace("；已改密的 agent 可运行 just -g recover windows rebind 系统目录".encode(), b"")
                    self.assertNotIn(b"just -g recover", expected)
                self.assertEqual(target.read_bytes(), expected)
                self.assertEqual((self.work / "etc" / f"{slug}-image").read_bytes(), after + b"\n")

    def test_shadow_has_one_root_and_no_password_material(self):
        self.fixture()
        shadow = self.root / "etc/shadow"
        good = shadow.read_text()
        for row in ("", good * 2, good.replace("!", "!$fixture"), good + "daemon:!x:0:0:99999:7:::\n"):
            shadow.write_text(row)
            self.verify(self.repack(DEBIAN), failure=True)
