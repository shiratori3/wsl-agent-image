"""用文件 fixture 与调用替身验证构建，不执行真实挂载、APT、网络或 WSL。"""

import hashlib
import os
from pathlib import Path
import pty
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unicodedata
import unittest


PROJECT = Path(__file__).resolve().parents[1]
TMP = PROJECT / ".tmp"
BASE = PROJECT / "lib/base.sh"
ASSETS = PROJECT / "assets/base"


class BaseBuildTests(unittest.TestCase):
    def setUp(self):
        TMP.mkdir(exist_ok=True)
        workspace = tempfile.TemporaryDirectory(prefix="debian13-agent-base.", dir=TMP)
        self.addCleanup(workspace.cleanup)
        self.tmp = Path(workspace.name)
        self.project = self.tmp / "project"
        self.cached_base = self.project / ".tmp/debian13-agent-base/Debian_WSL_AMD64_v1.26.0.0.wsl"
        (self.project / "lib").mkdir(parents=True)
        (self.project / "assets/apps").mkdir(parents=True)
        shutil.copy2(PROJECT / "build.sh", self.project / "build.sh")
        shutil.copy2(BASE, self.project / "lib/base.sh")
        shutil.copytree(ASSETS, self.project / "assets/base")
        templates = "assets/setup/fcitx5/templates"
        shutil.copytree(PROJECT / templates, self.project / templates)
        (self.project / "components.lock.json").write_text("{}")
        (self.project / "lib/team.py").write_text("print('team fixture')\n")
        shutil.copyfile(PROJECT / "lib/official_history.py", self.project / "lib/official_history.py")
        shutil.copyfile(PROJECT / "lib/targets.py", self.project / "lib/targets.py")
        (self.project / "assets/apps/fixture").write_text("APP")
        (self.project / "lib/provision-apps.sh").write_text("fixture, not executed\n")
        self.inputs = self.tmp / "input files"
        self.inputs.mkdir()
        self.output = self.tmp / "new rootfs"

    def shell(self, code, *args, data=None):
        home = self.tmp / "home"
        home.mkdir(exist_ok=True)
        return subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-c", code, "test", *map(str, args)],
            cwd=self.tmp,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            capture_output=True,
            text=True,
            input=data,
            timeout=15,
        )

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fcitx_run_is_scoped_to_new_application(self):
        launcher = PROJECT / "assets/setup/fcitx-run"
        result = self.shell(r'''
set -e
fcitx5-remote() { if [[ -f started ]]; then echo 1; else echo 0; fi; }
fcitx5() { [[ $1 == -d ]] && : > started; }
export -f fcitx5 fcitx5-remote
export DISPLAY=:0 PATH=/nonexistent
/bin/bash "$1" /bin/bash -c 'echo "$GTK_IM_MODULE $XMODIFIERS $GDK_BACKEND $1"' test 'a b'
[[ -f started && -z ${GTK_IM_MODULE:-} ]]
fcitx5() { exit 20; }
export -f fcitx5
/bin/bash "$1" /bin/true
''', launcher)
        self.assert_ok(result)
        self.assertEqual(result.stdout.strip(), "fcitx @im=fcitx x11 a b")

    def test_internal_cli_refuses_to_run_on_build_host(self):
        for entry, args in ((BASE, ["--chroot"]),
                            (BASE, ["--namespace", str(self.tmp), str(self.inputs), str(PROJECT)]),
                            (PROJECT / "lib/provision-apps.sh", [str(self.inputs)])):
            with self.subTest(entry=entry, args=args):
                result = self.shell('exec /bin/bash "$@"', entry, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr, "staging")

    def archive(self, suffix, compressed):
        base = self.tmp / f"base{suffix}"
        data = self.tmp / "file"
        data.write_bytes(b"test fixture")
        with tarfile.open(base, "w:gz" if compressed else "w:") as archive:
            archive.add(data, arcname="fixture")
        return base, hashlib.sha256(base.read_bytes()).hexdigest()

    def build(self, mode="ok", bad_digest=False, suffix=".tar.gz", compressed=True):
        base, digest = self.archive(suffix, compressed)
        if bad_digest:
            digest = "0" * 64
        return self.run_build("--base", base, "--base-sha256", digest.upper(), mode=mode)

    def run_build(self, *base_args, mode="ok"):
        result = self.shell(
            r'''
source "$1"
mode=$2
target=$3
shift 3
require_host() { :; }
unshare() {
  printf 'unshare-called\n'
  [[ "$1 $2 $3 $4 $5 $6 $7" == '--mount --propagation private --pid --ipc --fork --kill-child' ]]
  shift 7
  [[ "$1" == /bin/bash && "$2" == */lib/base.sh && "$3" == --namespace ]]
  [[ "$(cat "$4/fixture")" == 'test fixture' && -d "$5" && -d "$6/assets/apps" ]]
  case "$mode" in
    broken) return 42 ;;
    collision) mkdir -- "$target"; printf untouched > "$target/collision" ;;
  esac
}
main "$@"
''',
            self.project / "build.sh",
            mode,
            self.output,
            *base_args,
            "--inputs", self.inputs,
            "--rootfs", self.output,
        )
        self.assertFalse(list(self.tmp.glob(".debian13-agent-build.*")))
        self.assertEqual(result.stderr.count("RESULT"), 1, result.stderr)
        return result

    def test_locked_cold_extract_keeps_only_noble_capabilities(self):
        base, digest = self.archive(".wsl", True)
        script = self.project / "build.sh"
        script.write_text(script.read_text().replace(
            "5ec7dc68216e75d1d4d4761474e99d8461a98d316537110314b137122a879e0f", digest))
        # 用小归档走真实冷解包；只记录 tar 参数，不在宿主创建带能力的程序。
        for distro in ("ubuntu-24.04", "debian-13"):
            for phase in ("--locked-system", "--locked-baseline"):
                with self.subTest(distro=distro, phase=phase):
                    result = self.shell(r'''
source "$1"
pin=$5
require_host() { :; }
python3() {
  case "$4" in
    preflight) return 0 ;;
    noble-base) printf 'base.wsl %s\n' "$pin" ;;
    *) exit 73 ;;
  esac
}
tar() {
  [[ -z $TAR_OPTIONS ]]
  printf 'arg=%s\n' "$@"
  command tar "$@"
}
run_phase() { [[ $(cat "$2/fixture") == 'test fixture' ]]; echo extracted; exit 0; }
TAR_OPTIONS=--no-xattrs
main --distro "$2" "$3" --base "$4" --base-sha256 "$5" --inputs "$6" --rootfs "$7"
''', script, distro, phase, base, digest, self.inputs, self.output)
                    self.assert_ok(result)
                    self.assertIn("extracted", result.stdout)
                    flags = [s for s in result.stdout.splitlines() if s.startswith("arg=") and "xattr" in s]
                    self.assertEqual(flags, ["arg=--xattrs", "arg=--xattrs-include=security.capability"]
                                     if distro == "ubuntu-24.04" else [])

    def test_default_base_uses_verified_local_snapshot(self):
        base, digest = self.archive(".wsl", True)
        self.cached_base.parent.mkdir(parents=True)
        base.rename(self.cached_base)
        original = self.cached_base.read_bytes()
        # 仅在脚本副本中用微型归档的摘要替换可信值，保留真实快照校验。
        script = self.project / "build.sh"
        trusted = "5ec7dc68216e75d1d4d4761474e99d8461a98d316537110314b137122a879e0f"
        self.assertIn(trusted, script.read_text())
        script.write_text(script.read_text().replace(trusted, digest))
        self.assert_ok(self.run_build())
        self.assertEqual((self.output / "fixture").read_bytes(), b"test fixture")
        self.assertEqual(self.cached_base.read_bytes(), original)

    def test_missing_or_corrupt_default_base_is_not_fetched_or_replaced(self):
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(self.cached_base.name, result.stderr)
        self.assertFalse(self.cached_base.parent.exists())
        self.assertNotIn("unshare-called", result.stdout)
        self.cached_base.parent.mkdir(parents=True)
        self.cached_base.write_bytes(b"corrupt")
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 不匹配", result.stderr)
        self.assertNotIn("unshare-called", result.stdout)
        self.assertEqual(self.cached_base.read_bytes(), b"corrupt")
        self.assertFalse(self.output.exists())

    def test_base_options_must_be_paired(self):
        base, digest = self.archive(".wsl", True)
        for option, value in (("--base", base), ("--base-sha256", digest)):
            with self.subTest(option=option):
                result = self.run_build(option, value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("必须同时指定", result.stderr)
                self.assertNotIn("unshare-called", result.stdout)

    def test_checks_snapshot_then_publishes_tar_or_wsl(self):
        for suffix, compressed in ((".tar", False), (".tar.gz", True), (".wsl", False), (".wsl", True)):
            with self.subTest(suffix=suffix, compressed=compressed):
                self.assert_ok(self.build(suffix=suffix, compressed=compressed))
                self.assertEqual((self.output / "fixture").read_bytes(), b"test fixture")
                shutil.rmtree(self.output)

    def test_bad_hash_never_enters_namespace(self):
        result = self.build(bad_digest=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 不匹配", result.stderr)
        self.assertNotIn("unshare-called", result.stdout)
        self.assertFalse(self.output.exists())

    def test_failed_namespace_cleanup_and_no_output(self):
        result = self.build(mode="broken")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("退出码 42", result.stderr)
        self.assertFalse(self.output.exists())

    def test_existing_dangling_symlink_is_rejected(self):
        self.output.symlink_to(self.tmp / "missing")
        result = self.build()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unshare-called", result.stdout)
        self.assertTrue(self.output.is_symlink())

    def test_output_created_by_another_process_is_not_overwritten(self):
        result = self.build(mode="collision")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.output.iterdir()), [self.output / "collision"])
        self.assertEqual((self.output / "collision").read_text(), "untouched")

    def namespace(self, mode, phase=None, distro="debian-13"):
        root = self.tmp / "staging"
        for directory in ("etc", "tmp", "proc", "run", "dev"):
            (root / directory).mkdir(parents=True)
        resolver = self.tmp / "host-resolv.conf"
        resolver.write_text("nameserver 192.0.2.1\n")
        result = self.shell(
            r'''
AGENT_DISTRO=$7
if [[ $6 == lean ]]; then AGENT_PROFILE=core; fi
source "$1"
root=$2
inputs=$3
resolver=$5
mode=$6
phase=${8-full}
if [[ "$phase" == system ]]; then inputs=; fi
HTTP_PROXY='' no_proxy='localhost,127.0.0.1'
mount() {
  printf 'mount %s\n' "${!#}"
  if [[ "$1" == --bind ]]; then [[ "$3" == "$inputs" ]]; fi
  if [[ "$1" == -o ]]; then
    [[ "$2" == remount,bind,ro,nosuid,nodev && "$mode" != remount-failure ]]
  fi
}
umount() { printf 'unmount %s\n' "$2"; }
mknod() { :; }
python3() {
  [[ "$AGENT_DISTRO" == ubuntu-24.04 && "$phase" != system &&
     "$*" == "-I -B $project/lib/targets.py stage $root$BUILD" &&
     -f "$root$BUILD/lib/team.py" && -f "$root$BUILD/assets/apps/fixture" ]]
  echo staged
}
install() {
  if [[ "$4" == /etc/resolv.conf ]]; then
    [[ "$phase" != apps ]]
    command install -m 0644 -- "$resolver" "$5"
  else
    command install "$@"
  fi
}
env() {
  printf '%s\n' 'chroot-called' "$@"
  [[ "$mode" != chroot-failure ]]
  if [[ $mode == leftover ]]; then ln -s missing "$root/tmp/ubuntu2404-agent-apps-test"; fi
  if [[ "$phase" == system ]]; then
    [[ ! -e "$root$INPUTS" ]]
    [[ "$(find "$root$BUILD" ! -type d -printf '%P\n' | LC_ALL=C sort)" == \
       "$(printf '%s\n' "assets/base/$OS_ID.sources" assets/base/policy-rc.d base.sh build-resolv.conf | LC_ALL=C sort)" ]]
  else
    [[ -f "$root$BUILD/provision-apps.sh" && -f "$root$BUILD/assets/apps/fixture" ]]
    if [[ $mode == lean ]]; then
      cmp "$project/lib/profiles.py" "$root$BUILD/lib/profiles.py"
      cmp "$project/assets/lean/fixture" "$root$BUILD/assets/lean/fixture"
    fi
    if [[ $AGENT_DISTRO == ubuntu-24.04 && ( $phase == audit-noble || $phase == locked ) ]]; then
      cmp "$project/lib/system.ubuntu-24.04.lock" "$root$BUILD/system.ubuntu-24.04.lock"
      cmp "$project/lib/noble_tools.py" "$root$BUILD/lib/noble_tools.py"
      [[ ! -e "$root$BUILD/system.lock" ]]
    else
      [[ ! -e "$root$BUILD/lib/noble_tools.py" ]]
    fi
    for file in base/wslg-restart setup/fcitx5/templates/{profile,config,classicui.conf,default.custom.yaml,wanxiang-default.custom.yaml}; do
      cmp -- "$project/assets/$file" "$root$BUILD/assets/$file"
    done
  fi
  if [[ "$phase" == apps ]]; then
    [[ ! -e "$root$BUILD/build-resolv.conf" ]]
  else
    cmp -- "$resolver" "$root$BUILD/build-resolv.conf"
  fi
}
in_namespace "$root" "$inputs" "$4" "${@:8}"
''',
            BASE, root, self.inputs, self.project, resolver, mode, distro, *([] if phase is None else [phase]),
        )
        order = [line.removeprefix(f"unmount {root}") for line in result.stdout.splitlines()
                 if line.startswith("unmount ")]
        expected = ["/dev/shm", "/dev/pts", "/dev", "/run", "/proc"]
        if phase != "system":
            expected.insert(0, "/tmp/debian13-agent-inputs")
        self.assertEqual(order, expected, result.stdout + result.stderr)
        return result, root

    def test_missing_local_assets_are_reported(self):
        for name in ("base/wslg-restart", "setup/fcitx5/templates/profile"):
            with self.subTest(name=name):
                path = self.project / "assets" / name
                path.unlink()
                result = self.shell('source "$1"; check_local_assets "$2"', BASE, self.project / "assets")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                shutil.copyfile(PROJECT / "assets" / name, path)

    def test_system_namespace_needs_no_application_inputs_or_templates(self):
        self.inputs.rmdir()
        (self.project / "lib/provision-apps.sh").unlink()
        (self.project / "lib/team.py").unlink()
        shutil.rmtree(self.project / "assets/apps")
        result, root = self.namespace("ok", "system")
        self.assert_ok(result)
        self.assertIn("--chroot\nsystem\n", result.stdout)
        self.assertFalse(list((root / "tmp").iterdir()))

    def test_ubuntu_rejects_unlocked_namespace_before_staging(self):
        for args in ([], ["system"], ["apps"]):
            result = self.shell('AGENT_DISTRO=ubuntu-24.04; source "$1"; shift; in_namespace "$@"',
                                BASE, self.tmp / "unused", self.inputs, self.project, *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("仅允许 locked 或 audit-noble", result.stderr)

    def test_audit_noble_namespace_uses_only_noble_lock_and_keeps_root(self):
        (self.project / "lib/system.ubuntu-24.04.lock").write_text("Ubuntu fixture\n")
        (self.project / "lib/noble_tools.py").write_text("print('Ubuntu tools')\n")
        (self.project / "lib/system.lock").write_text("Debian fixture\n")
        result, root = self.namespace("ok", "audit-noble", "ubuntu-24.04")
        self.assert_ok(result)
        self.assertIn("--chroot\naudit-noble\n", result.stdout)
        self.assertIn("staged", result.stdout)
        self.assertFalse(list((root / "tmp").iterdir()))

    def test_ubuntu_locked_namespace_stages_tools(self):
        (self.project / "lib/system.ubuntu-24.04.lock").write_text("Ubuntu fixture\n")
        (self.project / "lib/noble_tools.py").write_text("print('Ubuntu tools')\n")
        result, root = self.namespace("ok", "locked", "ubuntu-24.04")
        self.assert_ok(result)
        self.assertLess(result.stdout.index("staged"), result.stdout.index("chroot-called"))
        self.assertIn("AGENT_DISTRO=ubuntu-24.04", result.stdout.splitlines())
        self.assertFalse(list((root / "tmp").iterdir()))

    def test_debian_locked_namespace_needs_no_noble_tools(self):
        (self.project / "lib/system.lock").write_text("Debian fixture\n")
        result, _ = self.namespace("ok", "locked")
        self.assert_ok(result)

    def test_lean_namespace_stages_plan_and_templates(self):
        (self.project / "lib/system.lock").write_text("Debian fixture\n")
        (self.project / "lib/profiles.py").write_text("fixture\n")
        (self.project / "assets/lean").mkdir()
        (self.project / "assets/lean/fixture").write_text("fixture\n")
        result, _ = self.namespace("lean", "locked")
        self.assert_ok(result)
        self.assertIn("AGENT_PROFILE=core", result.stdout.splitlines())

    def test_ubuntu_locked_namespace_rejects_application_residue(self):
        (self.project / "lib/system.ubuntu-24.04.lock").write_text("Ubuntu fixture\n")
        (self.project / "lib/noble_tools.py").write_text("print('Ubuntu tools')\n")
        result, _ = self.namespace("leftover", "locked", "ubuntu-24.04")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/tmp/ubuntu2404-agent-apps-test", result.stderr)

    def test_apps_namespace_uses_inputs_without_host_dns(self):
        result, root = self.namespace("ok", "apps")
        self.assert_ok(result)
        self.assertIn("--chroot\napps\n", result.stdout)
        self.assertFalse(list((root / "tmp").iterdir()))

    def test_namespace_flags_payload_proxy_and_cleanup(self):
        result, root = self.namespace("ok")
        self.assert_ok(result)
        for entry in ("DEBIAN_FRONTEND=noninteractive", "SYSTEMD_OFFLINE=1",
                      "DEBIAN13_AGENT_DOCKER_SOURCE=aliyun",
                      "HTTP_PROXY=", "no_proxy=localhost,127.0.0.1",
                      "/tmp/debian13-agent-build/base.sh", "--chroot"):
            self.assertIn(entry, result.stdout.splitlines())
        self.assertFalse(list((root / "tmp").iterdir()))

    def test_readonly_remount_failure_unmounts_without_chroot(self):
        result, _ = self.namespace("remount-failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("chroot-called", result.stdout)

    def test_chroot_failure_unmounts_without_publication(self):
        result, _ = self.namespace("chroot-failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("chroot-called", result.stdout)

    def test_docker_key_requires_exactly_one_matching_primary(self):
        fingerprint = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
        valid = f"pub:::::::::::\nfpr:::::::::{fingerprint}:\nsub:::::::::::\nfpr:::::::::OTHER:\n"
        for values in (valid, valid + "pub:::::::::::\nfpr:::::::::OTHER:\n",
                       valid.replace(fingerprint, "OTHER", 1), ""):
            result = self.shell('source "$1"; matches_docker_key', BASE, data=values)
            self.assertEqual(result.returncode, 0 if values == valid else 1, values)

    def test_docker_repository_has_explicit_source_without_fallback(self):
        for option, expected in (("", "https://mirrors.aliyun.com/docker-ce/linux/debian"),
                                 ("official", "https://download.docker.com/linux/debian")):
            result = self.shell('source "$1"; DEBIAN13_AGENT_DOCKER_SOURCE="$2" docker_repository',
                                BASE, option)
            self.assert_ok(result)
            self.assertEqual(result.stdout.strip(), expected)
        result = self.shell('source "$1"; DEBIAN13_AGENT_DOCKER_SOURCE=unknown docker_repository', BASE)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)

    def test_agent_starts_locked_without_privileged_group_or_online_theme_install(self):
        result = self.shell(
            r'''
source "$1"
useradd() { printf 'useradd %s\n' "$*"; }
chage() { printf 'chage %s\n' "$*"; }
usermod() { printf 'usermod %s\n' "$*"; }
install() { if [[ "$*" == *" -o root -g root "* ]]; then printf 'install %s\n' "$*"; fi; }
install_terminal_hooks() { printf 'hooks %s\n' "$*"; }
git() { printf '%s\n' '意外的 Git 调用' >&2; return 68; }
install_agent
''',
            BASE,
        )
        self.assert_ok(result)
        self.assertEqual(result.stdout.splitlines(), [
            "useradd --create-home --user-group --uid 1000 --shell /bin/zsh --password ! agent",
            "chage -d 0 agent",
            "usermod --password ! root",
            "install -D -o root -g root -m 0644 -- /dev/null /var/lib/systemd/linger/agent",
            "install -D -o root -g root -m 0755 -- /tmp/debian13-agent-build/assets/base/"
            "debian13-agent-init /usr/local/sbin/debian13-agent-init",
            "install -D -o root -g root -m 0755 -- /tmp/debian13-agent-build/assets/base/"
            "debian13-agent-terminal /usr/local/bin/debian13-agent-terminal",
            "install -D -o root -g root -m 0755 -- /tmp/debian13-agent-build/assets/base/"
            "wslg-restart /usr/local/bin/wslg-restart",
            "hooks /etc",
        ])

    def test_chroot_passes_inputs_to_apps_and_only_then_finalizes(self):
        application = self.project / "provision-apps.sh"
        application.write_text(
            'test "$AGENT_DISTRO" = debian-13 || exit 99; printf "apps %s\\n" "$1"; test "${APP_FAIL:-0}" = 0\n'
        )
        for failure in ("0", "1"):
            with self.subTest(failure=failure):
                result = self.shell(
                    r'''
source "$1"
BUILD=$2 INPUTS=$3
export APP_FAIL=$4
check_base() { :; }
block_service_starts() { :; }
restore_service_policy() { echo 'policy restored'; }
install_system_packages() { :; }
install_docker_packages() { :; }
install_agent() { :; }
prepare_wsl() { printf 'wsl fixture\n'; }
finalize_image() { printf 'identity fixture\n'; }
in_chroot
''',
                    BASE, self.project, self.inputs, failure,
                )
                self.assertIn(f"wsl fixture\n[debian13-agent-build] OK 基础系统\n"
                              f"[debian13-agent-build] START 应用制品\napps {self.inputs}\n",
                              result.stdout)
                if failure == "0":
                    self.assert_ok(result)
                    self.assertIn("team fixture", result.stdout)
                    self.assertIn("policy restored", result.stdout)
                    self.assertIn("identity fixture", result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("identity fixture", result.stdout)

    def test_windows_links_need_no_host_mount_and_refuse_conflicts(self):
        directory = self.tmp / "empty bin"
        directory.mkdir()
        code = r'''
source "$1"
chown() { [[ $1 == -h && $2 == root:root && $3 == -- && -L $4 ]] || exit 69; echo "${4##*/}"; }
install_windows_links "$2"
'''
        conflict = directory / "explorer.exe"
        conflict.symlink_to("missing")
        result = self.shell(code, BASE, directory)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(directory.iterdir()), [conflict])
        self.assertEqual(conflict.readlink(), Path("missing"))
        conflict.unlink()
        conflict.write_text("original")
        self.assertNotEqual(self.shell(code, BASE, directory).returncode, 0)
        self.assertEqual(conflict.read_text(), "original")
        conflict.unlink()
        result = self.shell(code, BASE, directory)
        self.assert_ok(result)
        expected = {Path(target).name: Path("/etc/debian13-agent-windows-root") / target for target in (
            "System32/wsl.exe", "System32/WindowsPowerShell/v1.0/powershell.exe",
            "System32/cmd.exe", "System32/clip.exe", "explorer.exe")}
        self.assertCountEqual(result.stdout.splitlines(), expected)
        self.assertEqual({p.name: p.readlink() for p in directory.iterdir()}, expected)

    def test_split_chroot_runs_only_requested_steps(self):
        (self.project / "provision-apps.sh").write_text('echo applications\n')
        for phase, expected in (
            ("system", ["check", "block", "debian", "docker", "packages", "restore", "reset"]),
            ("apps", ["check", "packages", "agent", "wsl", "applications", "team fixture", "final"]),
        ):
            with self.subTest(phase=phase):
                result = self.shell(r'''
source "$1"
BUILD=$2 INPUTS=$3
log() { :; }
check_base() { echo check; }
block_service_starts() { echo block; }
install_system_packages() { echo debian; }
install_docker_packages() { echo docker; }
restore_service_policy() { echo restore; }
finish_system_layer() { echo reset; }
check_system_packages() { echo packages; }
install_agent() { echo agent; }
prepare_wsl() { echo wsl; }
finalize_image() { echo final; }
in_chroot "$4"
''', BASE, self.project, self.inputs, phase)
                self.assert_ok(result)
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_apps_requires_installed_debian_and_docker_packages(self):
        for state in ("installed", "unpacked", "missing"):
            with self.subTest(state=state):
                result = self.shell(r'''
source "$1"
state=$2
check_base() { :; }
block_service_starts() { exit 91; }
install_system_packages() { exit 92; }
install_docker_packages() { exit 93; }
dpkg-query() {
  [[ " $* " == *" zsh "* && " $* " == *" just "* && " $* " == *" docker-ce "* ]] || return 2
  shift 2
  for package in "$@"; do
    if [[ "$package" == docker-ce ]]; then
      [[ "$state" != missing ]] || return 1
      echo "$state"
    else
      echo installed
    fi
  done
}
install_agent() { echo agent; exit 0; }
in_chroot apps
''', BASE, state)
                if state == "installed":
                    self.assert_ok(result)
                    self.assertIn("agent\n", result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("系统层软件包未完整安装", result.stderr)
                    self.assertNotIn("agent\n", result.stdout)

    def test_unknown_phase_rejected_before_staging(self):
        for command in ('in_namespace "$2" "" "" invalid', 'in_chroot invalid'):
            result = self.shell('source "$1"; check_base() { exit 91; }; ' + command, BASE, self.tmp)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("未知构建阶段", result.stderr)

    def test_policy_restores_original_or_absence(self):
        policy = self.tmp / "policy-rc.d"
        for original in ("absent", "file", "symlink"):
            with self.subTest(original=original):
                if original == "file":
                    policy.write_text("original")
                elif original == "symlink":
                    policy.unlink()
                    policy.symlink_to("missing")
                result = self.shell(r'''
source "$1"
BUILD=$2
block_service_starts "$3"
cmp "$3" "$BUILD/assets/base/policy-rc.d"
restore_service_policy "$3"
''', BASE, self.project, policy)
                self.assert_ok(result)
                if original == "file":
                    self.assertEqual(policy.read_text(), "original")
                elif original == "symlink":
                    self.assertEqual(policy.readlink(), Path("missing"))
                else:
                    self.assertFalse(policy.exists())

    def test_system_layer_removes_build_identity_without_final_marker(self):
        etc = self.tmp / "etc"
        state = self.tmp / "state"
        etc.mkdir()
        (state / "dbus").mkdir(parents=True)
        (state / "systemd").mkdir()
        for path in (etc / "resolv.conf", etc / "machine-id", etc / "debian13-agent-image",
                     state / "dbus/machine-id", state / "systemd/random-seed"):
            path.write_text("private")
        self.assert_ok(self.shell('source "$1"; finish_system_layer "$2" "$3"', BASE, etc, state))
        self.assertEqual(list(etc.iterdir()), [etc / "machine-id"])
        self.assertEqual((etc / "machine-id").read_bytes(), b"")
        self.assertEqual((state / "dbus/machine-id").readlink(), Path("/etc/machine-id"))
        self.assertFalse((state / "systemd/random-seed").exists())

    def test_identity_replaces_symlinks_without_touching_targets(self):
        etc = self.tmp / "etc"
        dbus = self.tmp / "dbus"
        etc.mkdir()
        dbus.mkdir()
        fixture = self.tmp / "sentinel"
        fixture.write_bytes(b"unchanged")
        for name in ("machine-id", "debian13-agent-image", "resolv.conf"):
            (etc / name).symlink_to(fixture)
        (dbus / "machine-id").write_text("not-an-image-id")
        result = self.shell(
            'source "$1"; BUILD="$2"; write_image_identity "$3" "$4"',
            BASE, self.project, etc, dbus,
        )
        self.assert_ok(result)
        marker = etc / "debian13-agent-image"
        self.assertEqual(marker.read_bytes(), b"debian13-agent-v1\n")
        self.assertEqual(stat.S_IMODE(marker.lstat().st_mode), 0o644)
        for name in ("machine-id", "debian13-agent-image", "resolv.conf"):
            self.assertTrue(stat.S_ISREG((etc / name).lstat().st_mode))
        self.assertEqual((etc / "machine-id").read_bytes(), b"")
        self.assertEqual((etc / "resolv.conf").read_bytes(), b"nameserver 127.0.0.13\n")
        self.assertEqual((dbus / "machine-id").readlink(), Path("/etc/machine-id"))
        self.assertEqual(fixture.read_bytes(), b"unchanged")

    def test_guidance_quotes_current_instance_and_never_runs_wsl(self):
        result = self.shell('WSL_DISTRO_NAME="$2" /bin/bash "$1"',
                            ASSETS / "debian13-agent-help", "Test's Copy")
        self.assert_ok(result)
        self.assertIn("wsl.exe --terminate 'Test''s Copy'", result.stdout)
        self.assertIn("wsl.exe --distribution 'Test''s Copy' --user root --cd / `\n"
                      "      --exec /usr/local/sbin/debian13-agent-init", result.stdout)
        self.assertLessEqual(len(result.stdout.splitlines()), 32)
        for line in result.stdout.splitlines():
            self.assertLessEqual(sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
                                     for c in line), 78, line)
        self.assertIn("http://localhost:6768/", result.stdout)
        self.assertIn("http://localhost:3431/", result.stdout)
        for command in ("init", "list", "config history", "config diff", "config restore",
                        "passwd paseo show", "passwd magpie show",
                        "recover wslg check", "recover wslg restart", "service opencode status",
                        "service opencode ready", "service mcp list"):
            self.assertIn(f"just -g {command}", result.stdout)
        self.assertIn("chezmoi", result.stdout)
        for item in ("Windows 向导选项 5", "just -g config restore 20.mise.sh", "无参数为全量",
                     "~/.config/zsh/99.local.sh", "XDG", "代理绕过"):
            self.assertIn(item, result.stdout)
        self.assertIn("断开所有 WSLg 窗口", result.stdout)
        self.assertNotIn("--shutdown", result.stdout)

    def test_missing_user_bus_is_not_reported_as_inactive(self):
        result = self.shell('PATH=/nonexistent /bin/bash "$1" --services',
                            ASSETS / "debian13-agent-help")
        self.assert_ok(result)
        self.assertEqual(result.stdout.count("无法查询状态"), 2)
        self.assertEqual(result.stdout.count("just -g service manager status"), 1)
        self.assertNotIn("未启动", result.stdout)

    def test_service_summary_checks_every_unit_and_port_without_reading_secrets(self):
        script = r'''
python3() {
  case "$4" in
    summary) echo "$MODE" ;;
    ui-check) echo ui >> checks; [[ $FAILED != ui ]] ;;
    *) exit 1 ;;
  esac
}
timeout() {
  case "$2" in
    systemctl) if [[ $5 == "$FAILED" ]]; then echo failed; else echo active; fi ;;
    bash) echo "$6" >> ports; [[ $6 != "$MISSING" ]] ;;
    *) exit 1 ;;
  esac
}
export -f python3 timeout
export MODE=$2 MISSING=$3 FAILED=$4
/bin/bash "$1" --services
'''
        helper = ASSETS / "debian13-agent-help"
        result = self.shell(script, helper, "mihomo", "", "")
        self.assert_ok(result)
        self.assertEqual((self.tmp / "ports").read_text().splitlines(), ["6768", "3431", "3426", "7890", "9090"])
        for value in ("127.0.0.1:7890", "http://127.0.0.1:9090/ui/",
                      "后端：http://127.0.0.1:9090", "查看密钥：just -g passwd zashboard show"):
            self.assertIn(value, result.stdout)
        self.assertEqual(result.stdout.count("[运行中]"), 3)
        self.assertEqual((self.tmp / "checks").read_text(), "ui\n")
        for mode in ("panel", "mihomo"):
            for missing, failed in (("9090", ""), ("", "ui"), ("", "mihomo.service")):
                result = self.shell(script, helper, mode, missing, failed)
                self.assert_ok(result)
                self.assertNotIn("9090/ui/", result.stdout)
                self.assertNotIn("secret", result.stdout)
                self.assertEqual(result.stdout.count("[运行中]"), 2)
        (self.tmp / "ports").unlink()
        result = self.shell(script, helper, "panel", "", "")
        self.assert_ok(result)
        self.assertIn("Mihomo（仅面板） [运行中]", result.stdout)
        self.assertIn("http://127.0.0.1:9090/ui/", result.stdout)
        self.assertIn("Clash 订阅：", result.stdout)
        self.assertIn("just -g proxy sub", result.stdout)
        self.assertNotIn("7890", result.stdout)
        self.assertEqual((self.tmp / "ports").read_text().splitlines(), ["6768", "3431", "3426", "9090"])
        result = self.shell(script, helper, "windows", "3426", "paseo.service")
        self.assert_ok(result)
        self.assertIn("端口未就绪：3426", result.stdout)
        self.assertIn("Paseo [启动失败]", result.stdout)
        for value in ("Zashboard", "mihomo", "7890", "网关 3426 已就绪", "运行中", "http://localhost:"):
            self.assertNotIn(value, result.stdout)

    def test_panel_footer_and_manual_summary_keep_credentials_and_commands_separate(self):
        helper = self.tmp / "help"
        helper.write_text((ASSETS / "debian13-agent-help").read_text().replace("/usr/bin/python3", "python3"))
        for option, ready, reveal in (("--footer", "yes", False), ("--services", "yes", False),
                                      ("--panel-footer", "no", False), ("--panel-footer", "yes", True),
                                      ("--panel-summary", "yes", True), ("--panel-summary", "no", False)):
            result = self.shell(r'''
python3() {
  case "$4" in
    summary) echo panel ;;
    ui-check) [[ $READY == yes ]] ;;
    secret) echo 'Zashboard 密钥：TEST_ONLY' ;;
    *) exit 1 ;;
  esac
}
timeout() { if [[ $2 == systemctl ]]; then echo active; fi; }
export READY=$3
export -f python3 timeout
/bin/bash "$1" "$2"
''', helper, option, ready)
            self.assert_ok(result)
            lines = result.stdout.splitlines()
            self.assertEqual(result.stdout.count("TEST_ONLY"), int(reveal))
            self.assertEqual("面板密钥请勿转发。" in lines, reveal and option == "--panel-summary")
            start = lines.index("管理凭据：just -g passwd    本地 chezmoi：just -g config")
            if reveal:
                self.assertLess(lines.index("Zashboard 密钥：TEST_ONLY"), start)
            footer = "\n".join(lines[start:])
            self.assertLessEqual(len(footer.splitlines()), 5)
            self.assertNotIn("开始开发：", footer)
            for text in ("管理凭据：just -g passwd", "just -g proxy sub", "本地 chezmoi：just -g config", "just -g list"):
                self.assertEqual(footer.count(text), 1, text)
            self.assertEqual("just -g passwd zashboard reset（重启 Mihomo）" in footer, ready == "yes")

    def test_installed_proxy_does_not_block_first_summary(self):
        script = r'''
python3() { [[ $4 == summary ]] || exit 1; echo "$MODE"; }
timeout() {
  if [[ $2 == systemctl ]]; then echo "$5" >> checks; echo active; return; fi
  if [[ $2 == /usr/local/bin/debian13-agent-memory ]]; then
    [[ $1 == 2 && $3 == check ]] || exit 99
    return 124
  fi
  echo "$6" >> checks
}
sleep() { exit 9; }
export -f python3 timeout sleep
export MODE=$2
/bin/bash "$1" --services --wait
'''
        for mode, label in (("pending", "待配置节点"), ("standby", "未选用")):
            result = self.shell(script, ASSETS / "debian13-agent-help", mode)
            self.assert_ok(result)
            self.assertIn(f"Mihomo [已安装，{label}]", result.stdout)
            self.assertIn("内存限制尚未确认，不影响初始化", result.stdout)
            self.assertNotIn("9090/ui/", result.stdout)
            self.assertNotIn("secret", result.stdout)
            self.assertEqual(result.stdout.count("[运行中]"), 2)
        checks = (self.tmp / "checks").read_text()
        for value in ("mihomo.service", "7890", "9090"):
            self.assertNotIn(value, checks)

    def test_first_summary_waits_for_gateway_and_prints_only_final_state(self):
        result = self.shell(r'''
python3() { echo none; }
timeout() {
  if [[ $2 == systemctl ]]; then echo active; return; fi
  if [[ $2 == /usr/local/bin/debian13-agent-memory ]]; then
    [[ $1 == 2 && $3 == check && -f retry ]] || exit 99
    echo '内存只读检查'
    return
  fi
  [[ $6 != 3426 || -f retry ]]
}
sleep() { : > retry; }
export -f python3 timeout sleep
/bin/bash "$1" --services --wait
''', ASSETS / "debian13-agent-help")
        self.assert_ok(result)
        self.assertTrue((self.tmp / "retry").exists())
        self.assertEqual(result.stdout.count("内存只读检查"), 1)
        self.assertNotIn("用户总线已就绪", result.stdout)
        self.assertNotIn("网关 3426 已就绪", result.stdout)
        self.assertEqual(result.stdout.count("[运行中]"), 2)
        self.assertNotIn("端口未就绪", result.stdout)
        self.assertNotIn("--change", result.stdout)

    def test_guidance_uses_placeholder_for_missing_or_unsafe_instance_name(self):
        for instance in ("", "name\nunsafe", "name\tunsafe", "name\u2028unsafe", "name’unsafe"):
            with self.subTest(instance=instance):
                result = self.shell('WSL_DISTRO_NAME="$2" /bin/bash "$1"',
                                    ASSETS / "debian13-agent-help", instance)
                self.assert_ok(result)
                self.assertIn("wsl.exe --list --quiet", result.stdout)
                self.assertIn("wsl.exe --terminate '<实例名>'", result.stdout)
                self.assertNotIn("unsafe", result.stdout)

    def zsh_home(self):
        home = self.tmp / "home"
        snippets = home / ".config/zsh"
        shutil.copytree(ASSETS / "zsh", snippets)
        shutil.copy2(ASSETS / "zshenv", home / ".zshenv")
        shutil.copy2(ASSETS / "zshrc", home / ".zshrc")
        for file in (home / ".zshrc", snippets / "00.helper.sh", snippets / "85.login.sh"):
            file.write_text(file.read_text()
                            .replace("/usr/local/lib/debian13-agent/proxy.py", "$HOME/proxy.py")
                            .replace("/etc/debian13-agent-initialized", "$HOME/initialized"))
        return home

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证交互 Shell 行为")
    def test_zsh_login_waits_for_init_and_new_group_session(self):
        bindir = self.tmp / "home/.local/bin"
        bindir.mkdir(parents=True)
        call_log = self.tmp / "calls"
        commands = {
            "id": 'echo "$SESSION_GROUPS"',
            "python3": "echo none",
            "timeout": 'shift; if [ "$1" = systemctl ]; then exec "$@"; fi; exit 0',
            "passwd": (
                'printf "passwd %s\\n" "$*" >> "$CALL_LOG"; '
                'printf "agent %s %s 0\\n" "$LOGIN_STATE" "$LAST_CHANGE"'
            ),
            "paseo-password": 'printf "paseo-password %s\\n" "$*"',
            "magpie-password": 'printf "magpie-password %s\\n" "$*"',
            "systemctl": (
                'printf "systemctl %s\\n" "$*" >> "$CALL_LOG"; '
                'case "$3" in paseo.service) echo active ;; *) echo inactive; exit 3 ;; esac'
            ),
        }
        for name, script in commands.items():
            path = bindir / name
            path.write_text(f"#!/bin/sh\n{script}\n")
            path.chmod(0o755)
        shutil.copy2(ASSETS / "debian13-agent-help", bindir / "debian13-agent-help")
        (bindir / "debian13-agent-help").chmod(0o755)

        zshrc = self.zsh_home() / ".zshrc"
        for state, changed, complete, groups, ready in (
            ("L", "1970-01-01", True, "sudo", False), ("NP", "1970-01-01", True, "sudo", False),
            ("P", "1970-01-01", True, "sudo", False), ("P", "01/01/1970", True, "sudo", False),
            ("P", "2026-12-10", False, "agent sudo", False),
            ("P", "2026-12-10", True, "agent", False),
            ("P", "2026-12-10", True, "agent sudo", True), ("P", "12/10/2026", True, "sudo", True),
        ):
            with self.subTest(state=state, changed=changed):
                marker = self.tmp / "home/initialized"
                if complete:
                    marker.touch()
                else:
                    marker.unlink(missing_ok=True)
                call_log.write_text("")
                result = self.shell(
                    r'''
export LOGIN_STATE=$1 LAST_CHANGE=$2 CALL_LOG=$3 SESSION_GROUPS=$4
shift 4
zsh -dfc '
  source "$1"
  source "$2"
  [[ ! -s "$CALL_LOG" && $HISTSIZE == 2000 && $SAVEHIST == 1000 &&
     -o hist_ignore_all_dups && -o hist_ignore_space ]] || exit 65
  _debian13_agent_login
' test "$@"
''',
                    state, changed, call_log, groups, ASSETS / "zshenv", zshrc,
                )
                self.assert_ok(result)
                self.assertIn("passwd -S agent", call_log.read_text())
                if ready:
                    for app in ("paseo", "magpie"):
                        self.assertNotIn(f"{app}-password", result.stdout)
                        self.assertEqual(result.stdout.count(f"just -g passwd {app} show"), 1)
                    self.assertIn("Paseo [运行中] http://localhost:6768/", result.stdout)
                    self.assertIn("Magpie Web [未启动]", result.stdout)
                    self.assertNotIn("localhost:3431", result.stdout)
                    self.assertEqual(result.stdout.count("凭据请勿转发"), 1)
                    self.assertIn("服务详情：just -g services", result.stdout)
                    self.assertNotIn("本地 chezmoi", result.stdout)
                    self.assertIn("systemctl --user is-active", call_log.read_text())
                    self.assertNotIn("wsl.exe --terminate", result.stdout)
                else:
                    self.assertNotIn("paseo-password --first", result.stdout)
                    self.assertNotIn("systemctl", call_log.read_text())
                    self.assertEqual(result.stdout, "")

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证本地主题加载")
    def test_zsh_uses_only_preinstalled_zinit_and_reads_theme_file(self):
        home = self.zsh_home()
        zinit = home / ".local/share/zinit"
        theme = zinit / "plugins/romkatv---powerlevel10k"
        daemon = theme / "gitstatus/usrbin/gitstatusd"
        (zinit / "zinit.git").mkdir(parents=True)
        daemon.parent.mkdir(parents=True)
        (theme / "powerlevel10k.zsh-theme").write_text("# fixture\n")
        (zinit / "zinit.git/zinit.zsh").write_text(
            'zinit() { printf "%s|%s|%s\\n" "$*" "$ZINIT[PLUGINS_DIR]" "$GITSTATUS_DAEMON"; }\n'
        )
        (home / ".p10k.zsh").write_text("printf '%s\\n' '本地主题设置已加载'\n")
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    daemon.touch(mode=0o755)
                result = self.shell('zsh -dfc \'source "$HOME/.zshrc"\'')
                self.assert_ok(result)
                if installed:
                    self.assertEqual(result.stdout.splitlines(), [
                        f"light romkatv/powerlevel10k|{theme.parent}|{daemon}",
                        "本地主题设置已加载",
                    ])
                else:
                    self.assertEqual(result.stdout, "")

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证片段加载顺序")
    def test_snippets_only_use_windows_gateway_in_windows_mode(self):
        home = self.zsh_home()
        snippets = home / ".config/zsh"
        self.assertFalse((snippets / "99.local.sh").exists())
        (snippets / "99.local.sh").write_text(
            '[[ $HISTSIZE == 2000 && -o share_history && -n ${functions[compdef]-} ]] || exit 65\n'
            'echo local\n')
        (snippets / "90.theme.zshrc").write_text('echo unexpected\n')
        for file in snippets.glob("*.sh"):
            file.write_text('echo "${${(%):-%N}:t}" >> "$HOME/sourced"\n' + file.read_text())
        (home / "alias").symlink_to(home / ".config", target_is_directory=True)
        (home / "proxy.py").write_text(
            'import os,sys\nprint(os.environ["MODE"] if sys.argv[1]=="mode" else "echo " + " ".join(sys.argv[1:]))')
        for mode, output in (("none", "local\n"), ("windows", "shell windows\nlocal\n"),
                             ("mihomo", "local\nshell mihomo\n")):
            sourced = home / "sourced"
            sourced.write_text("")
            result = self.shell("""export MODE=$1
if [[ $MODE == windows ]]; then export XDG_CONFIG_HOME="$HOME/alias"; fi
zsh -dfc 'source "$HOME/.zshrc"; [[ $PNPM_HOME == "$HOME/.local/share/pnpm" && $path[1] == "$PNPM_HOME/bin" && ! -v _agent_zsh_phase ]]'
""", mode)
            self.assert_ok(result)
            self.assertEqual(result.stdout, output)
            self.assertEqual(sourced.read_text().splitlines(), [
                "01.core.sh", "80.completion.sh", "00.helper.sh", "10.path.sh",
                *(["11.proxy-wsl.sh"] if mode == "windows" else []),
                "20.mise.sh", "40.mise-pnpm.sh", "50.aliases.sh", "99.local.sh",
                "12.proxy-mihomo.sh", "85.login.sh",
            ])

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证自定义配置目录")
    def test_zsh_custom_xdg_preserves_inline_features_and_user_snippets(self):
        home = self.zsh_home()
        custom = home / "custom config/zsh"
        custom.mkdir(parents=True)
        names = ["01.core.sh", "12.proxy-mihomo.sh", "80.completion.sh", "85.login.sh", "99.local.sh"]
        for name in names:
            (custom / name).write_text(f"echo {name}\n")
        (custom / "11.proxy-wsl.sh").write_text("echo unexpected\n")
        (custom / "90.theme.zshrc").write_text("echo custom-theme\n")
        (home / ".config/zsh/99.local.sh").write_text("echo unexpected\n")
        (home / ".config/zsh/90.theme.zshrc").write_text("echo unexpected\n")
        (home / "proxy.py").write_text(
            'import sys\nprint("mihomo" if sys.argv[1]=="mode" else "echo " + " ".join(sys.argv[1:]))')
        zinit = home / ".local/share/zinit/zinit.git/zinit.zsh"
        zinit.parent.mkdir(parents=True)
        zinit.write_text("echo zinit\n")
        result = self.shell(r'''
export XDG_CONFIG_HOME="$HOME/custom config" ZDOTDIR="$HOME"
zsh -dic '
  [[ $HISTSIZE == 2000 && -o share_history && -n ${functions[compdef]-} &&
     -n ${functions[_debian13_agent_login]-} && ! -v _agent_zsh_base ]]
'
''')
        self.assert_ok(result)
        self.assertEqual(result.stdout.splitlines(), [*names, "shell mihomo", "zinit", "custom-theme"])

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证终端启动条件")
    def test_zsh_startup_order_and_login_gate(self):
        home = self.zsh_home()
        snippets = home / ".config/zsh"
        login = snippets / "85.login.sh"
        login.write_text(login.read_text().replace("EUID == 1000", f"EUID == {os.geteuid()}"))
        # 只记录登录检查，绝不读取密码状态、显示凭据或访问服务。
        passwd = home / ".local/bin/passwd"
        passwd.parent.mkdir(parents=True)
        passwd.write_text('#!/bin/sh\necho login >> "$HOME/events"\nexit 1\n')
        passwd.chmod(0o755)
        (snippets / "99.local.sh").write_text('echo local >> "$HOME/events"\n')
        (snippets / "90.theme.zshrc").write_text('echo theme >> "$HOME/events"\n')
        zinit = home / ".local/share/zinit/zinit.git/zinit.zsh"
        zinit.parent.mkdir(parents=True)
        events = home / "events"
        for flags, setup, status, expected in (
            ("-c", "", 0, ""),
            ("-ic", "", 0, "local zinit theme"),
            ("-ilc", "", 0, "local zinit theme"),
            ("-i", "", 0, "local zinit theme"),
            ("-il", "1", 0, "local zinit theme"),
            ("-il", "", 1, "local login zinit"),
            ("-il", "", 0, "local login zinit theme"),
        ):
            with self.subTest(flags=flags, setup=setup, status=status):
                events.write_text("")
                zinit.write_text(f'echo zinit >> "$HOME/events"\nreturn {status}\n')
                env = {"HOME": str(home), "ZDOTDIR": str(home), "TERM": "dumb",
                       "PATH": "/usr/bin:/bin", "_debian13_agent_setup_session": setup}
                cmd = ["zsh", "-d", flags]
                master, slave = pty.openpty()
                try:
                    if "c" in flags:
                        cmd.append("exit 0")
                    else:
                        os.write(master, b"exit 0\n")
                    subprocess.run(cmd, env=env, cwd=home, stdin=slave, stdout=slave, stderr=slave,
                                   check=True, timeout=5)
                finally:
                    os.close(master)
                    os.close(slave)
                self.assertEqual(events.read_text().split(), expected.split())

    @unittest.skipUnless(shutil.which("zsh"), "需要 zsh 验证旧入口兼容性")
    def test_old_zsh_glob_does_not_activate_new_snippets(self):
        home = self.zsh_home()
        (home / "proxy.py").write_text('print("echo unexpected")\n')
        result = self.shell(r'''
zsh -dfc '
  _agent_mode=mihomo _agent_proxy=$HOME/proxy.py _debian13_agent_setup_session=1
  HISTSIZE=123
  for file in "$HOME"/.config/zsh/*.sh(N.); do
    [[ ${file:t} == 11.proxy-wsl.sh ]] || source "$file"
  done
  [[ $HISTSIZE == 123 && -z ${functions[compdef]-} && -z ${functions[_debian13_agent_login]-} &&
     $_debian13_agent_setup_session == 1 && -n $PNPM_HOME ]]
'
''')
        self.assert_ok(result)
        self.assertEqual(result.stdout + result.stderr, "")


if __name__ == "__main__":
    unittest.main()
