"""Ubuntu 系统层离线合同；只操作临时目录，不运行真实 APT、挂载或 chroot。"""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]


class UbuntuBaseTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="ubuntu-base-")))

    def shell(self, code, *args, distro="ubuntu-24.04", error=None):
        result = subprocess.run(
            ["bash", "-c", 'source "$1/lib/base.sh"; BUILD=$PWD; shift\n' + code, "test", PROJECT, *args],
            cwd=self.root, env={"PATH": "/usr/bin:/bin", "AGENT_DISTRO": distro, "LANG": "C.UTF-8"},
            capture_output=True, text=True, timeout=10,
        )
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        return result.stdout

    def test_identity_and_reserved_accounts(self):
        code = r'''
arch=$1 collision=$2
dpkg() { [[ $1 == --print-architecture ]] && echo "$arch"; }
getent() { [[ "$*" == "$collision" ]]; }
check_base ./os-release
'''
        release = 'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n'
        for field in ("ubuntu", "24.04", "noble"):
            (self.root / "os-release").write_text(release.replace(field, "wrong"))
            self.shell(code, "amd64", "", error="Ubuntu 24.04 amd64")
        (self.root / "os-release").write_text(release)
        self.shell(code, "arm64", "", error="Ubuntu 24.04 amd64")
        self.shell(code, "amd64", "")
        for collision in ("passwd agent", "passwd 1000", "group agent", "group 1000"):
            self.shell(code, "amd64", collision, error="UID/GID 1000")
        self.shell(":", distro="ubuntu", error="未知发行版")

    def test_sources_and_package_contract(self):
        sources = (PROJECT / "assets/base/ubuntu.sources").read_text().strip().split("\n\n")
        self.assertEqual(len(sources), 2)
        for stanza, host, suites in zip(sources, ("archive", "security"), ("noble noble-updates", "noble-security")):
            self.assertEqual(dict(line.split(": ", 1) for line in stanza.splitlines()), {
                "Types": "deb", "URIs": f"https://{host}.ubuntu.com/ubuntu/", "Suites": suites,
                "Components": "main universe", "Architectures": "amd64",
                "Signed-By": "/usr/share/keyrings/ubuntu-archive-keyring.gpg",
            })
        for mode, host in (("official", "download.docker.com"), ("aliyun", "mirrors.aliyun.com/docker-ce")):
            text = self.shell('DEBIAN13_AGENT_DOCKER_SOURCE=$1 docker_sources', mode)
            self.assertIn(f"URIs: https://{host}/linux/ubuntu\nSuites: noble\n", text)
            self.assertIn("Signed-By: /etc/apt/keyrings/docker.asc 9DC858229FC7DD38854AE2D88D81803C0EBFCD88", text)
        packages = set(self.shell('printf "%s\\n" "${SYSTEM_PACKAGES[@]}"').split())
        self.assertTrue({"ubuntu-keyring", "ripgrep", "dnsmasq-base", "libatomic1"} <= packages)
        self.assertFalse({"just", "du-dust", "chromium", "chromium-sandbox", "chromium-browser", "snapd"} & packages)
        debian = set(self.shell('printf "%s\\n" "${SYSTEM_PACKAGES[@]}"', distro="debian-13").split())
        self.assertTrue({"just", "du-dust", "libatomic1"} <= debian)
        self.assertFalse({"chromium", "chromium-sandbox", "libopenh264-8", "mousepad"} & (debian | packages))

    def test_missing_lock_tools_and_unlocked_phases_block_before_changes(self):
        (self.root / "system.lock").write_text("Debian fixture\n")
        code = r'''
check_base() { :; }
block_service_starts() { exit 96; }
check_system_packages() { exit 97; }
install_agent() { exit 98; }
in_chroot "$@"
'''
        self.shell(code, "locked", error="system.ubuntu-24.04.lock")
        self.shell(code, "audit-noble", error="system.ubuntu-24.04.lock")
        self.shell(code, "audit-noble", distro="debian-13", error="仅限 Ubuntu")
        (self.root / "system.ubuntu-24.04.lock").write_text("Ubuntu fixture\n")
        for phase in ([], ["apps"], ["system"], ["full"], ["locked", "apps"]):
            self.shell(code, *phase, error="仅允许 locked 或 audit-noble")
        for phase in ("locked", "audit-noble"):
            self.shell(code, phase, error="noble_tools.py")
        (self.root / "lib").mkdir()
        (self.root / "lib/noble_tools.py").touch()
        for phase in ("locked", "audit-noble"):
            self.shell("INPUTS=$PWD\n" + code, phase, error="缺少 Ubuntu 工具输入")

    def test_only_successful_locked_build_writes_marker_and_both_restore_policy(self):
        (self.root / "system.ubuntu-24.04.lock").write_text("Ubuntu fixture\n")
        (self.root / "provision-apps.sh").write_text('echo "apps $AGENT_DISTRO $1"; exit "$APP_STATUS"\n')
        (self.root / "lib").mkdir()
        (self.root / "inputs/tools").mkdir(parents=True)
        (self.root / "etc").mkdir()
        (self.root / "assets/base").mkdir(parents=True)
        shutil.copyfile(PROJECT / "assets/base/resolv.conf", self.root / "assets/base/resolv.conf")
        (self.root / "lib/noble_tools.py").write_text('''
import os, sys
assert sys.flags.isolated and sys.dont_write_bytecode
assert sys.argv[1:] == ["install", os.getcwd() + "/inputs/tools"]
print("tools", os.environ["AGENT_DISTRO"])
if os.environ["FAIL"] == "tools":
    sys.exit("拒绝工具归档")
''')
        (self.root / "lib/team.py").write_text('''
import os, sys
print("team", os.environ["AGENT_DISTRO"])
if os.environ["FAIL"] == "team":
    sys.exit("导航验证失败")
''')
        code = r'''
export FAIL=$1 APP_STATUS=0
if [[ $FAIL == apps ]]; then APP_STATUS=1; fi
INPUTS=$PWD/inputs
check_base() { echo base; }
block_service_starts() { echo blocked; }
restore_service_policy() { echo "restored $1"; }
install_locked_system() { echo locked; }
install_system_packages() { exit 91; }
install_docker_packages() { exit 92; }
check_system_packages() { echo packages; }
install_agent() { echo agent; }
prepare_wsl() { echo wsl; }
check_image_accounts() { echo accounts; }
if [[ $2 == audit-noble ]]; then
  prepare_image_identity() { echo reset; }
  finalize_image() { exit 93; }
  write_image_identity() { exit 94; }
else
  finalize_image() { check_image_accounts; write_image_identity etc dbus; }
fi
in_chroot "$2"
'''
        marker = self.root / "etc/ubuntu2404-agent-image"
        output = self.shell(code, "success", "audit-noble")
        self.assertFalse(marker.exists())
        self.assertIn("非交付", output)
        self.assertIn("已验证项目模板和 just -g 导航", output)
        self.assertEqual([line for line in output.splitlines() if not line.startswith("[")], [
            "base", "blocked", "locked", "packages", "tools ubuntu-24.04", "agent", "wsl",
            f"apps ubuntu-24.04 {self.root}/inputs", "team ubuntu-24.04", "accounts", "reset",
            "restored /usr/sbin/policy-rc.d",
        ])
        for phase, error, skipped in (("tools", "拒绝工具归档", "\nagent\n"),
                                      ("apps", "", "team ubuntu-24.04"), ("team", "导航验证失败", "accounts")):
            for mode in ("audit-noble", "locked"):
                output = self.shell(code, phase, mode, error=error)
                self.assertTrue(output.endswith("restored /usr/sbin/policy-rc.d\n"))
                self.assertNotIn(skipped, output)
                self.assertNotIn("OK 收尾", output)
                self.assertFalse(marker.exists())
        foreign = self.root / "etc/debian13-agent-image"
        foreign.symlink_to("missing")
        self.shell(code, "success", "locked", error="混入 Debian 产品标记")
        self.assertFalse(marker.exists())
        foreign.unlink()
        output = self.shell(code, "success", "locked")
        self.assertIn("team ubuntu-24.04", output)
        self.assertEqual(output.count("restored /usr/sbin/policy-rc.d"), 1)
        self.assertIn("accounts\n[debian13-agent-build] OK 收尾", output)
        self.assertEqual(marker.read_bytes(), b"ubuntu2404-agent-v1\n")
        self.assertFalse(foreign.exists())

    def test_noble_lock_checks_debs_dpkg_and_both_apt_marks(self):
        (self.root / "system").mkdir()
        package = self.root / "system/fixture.deb"
        package.write_bytes(b"good")
        sha = hashlib.sha256(package.read_bytes()).hexdigest()
        (self.root / "system.ubuntu-24.04.lock").write_text(
            f"fixture 1 amd64 auto {sha} https://example.invalid/test\nbase 2 all manual - -\n")
        code = r'''
INPUTS=$PWD
mode=$1
BUILD=$PWD/$mode
mkdir "$BUILD"
cp "$SYSTEM_LOCK" "$BUILD/"
configure_debian_sources() { :; }
configure_docker_source() { :; }
systemctl() { [[ $1 == --root=/ && $2 == disable ]]; }
apt-get() { echo "apt $*"; }
apt-mark() {
  case $1 in
    auto|manual) printf '%s\n' "${@:2}" > "$BUILD/$1" ;;
    showauto|showmanual)
      cat "$BUILD/${1#show}"
      if [[ $mode == "$1" ]]; then echo extra; fi ;;
    *) exit 95 ;;
  esac
}
dpkg-query() {
  printf 'fixture 1 amd64 installed\nbase 2 all installed\n'
  if [[ $mode == dpkg ]]; then echo 'extra 3 all installed'; fi
}
install_locked_system
'''
        self.assertIn(str(package), self.shell(code, "success"))
        self.shell(code, "dpkg", error="已安装软件包")
        for mark in ("auto", "manual"):
            self.shell(code, "show" + mark, error=f"APT {mark} 标记")
        package.write_bytes(b"changed")
        self.assertNotIn("apt ", self.shell(code, "tampered", error="软件包摘要不符"))

    def test_runtime_paths_and_marker(self):
        etc = self.root / "etc"
        (etc / "zsh").mkdir(parents=True)
        (etc / "profile").write_text(". /etc/bash.bashrc\n")
        (self.root / "assets/base").mkdir(parents=True)
        shutil.copyfile(PROJECT / "assets/base/resolv.conf", self.root / "assets/base/resolv.conf")
        output = self.shell(r'''
write_image_identity etc dbus
install_terminal_hooks etc
install_terminal_hooks() { :; }
create_agent_account() { :; }
install() { echo "$*"; }
rm() { :; }
install_windows_links() { :; }
dnsmasq() { echo "$*"; }
systemctl() { echo "$*"; }
install_agent
prepare_wsl
''')
        self.assertEqual((etc / "ubuntu2404-agent-image").read_bytes(), b"ubuntu2404-agent-v1\n")
        self.assertFalse((etc / "debian13-agent-image").exists())
        self.assertIn("/usr/local/bin/wslg-restart", output)
        for name in ("help", "terminal", "init", "bind-windows", "dnsmasq.service", "dnsmasq.conf"):
            self.assertIn(f"ubuntu2404-agent-{name}", output)
        for path in (etc / "bash.bashrc", etc / "zsh/zshrc"):
            self.assertIn("/usr/local/share/ubuntu2404-agent/instance.just", path.read_text())
            self.assertNotIn("debian13", path.read_text())
        self.assertIn("_ubuntu2404_agent_setup_session=1", (etc / "zsh/zshrc").read_text())

    def test_cache_keys_use_only_selected_recipe(self):
        for leaf in ("lib/base.sh", "assets/base/policy-rc.d", "assets/base/debian.sources", "assets/base/ubuntu.sources"):
            (self.root / leaf).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(PROJECT / leaf, self.root / leaf)
        code = 'workspace=$PWD; source "$1/lib/system-cache.sh"; system_key "$PWD" base official'
        ubuntu = self.shell(code, PROJECT)
        debian = self.shell(code, PROJECT, distro="debian-13")
        self.assertNotEqual(ubuntu, debian)
        (self.root / "assets/base/ubuntu.sources").write_text("changed")
        self.assertNotEqual(ubuntu, self.shell(code, PROJECT))
        self.assertEqual(debian, self.shell(code, PROJECT, distro="debian-13"))
        (self.root / "assets/base/debian.sources").unlink()
        self.shell(code, PROJECT)
