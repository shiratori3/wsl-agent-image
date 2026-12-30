"""只用合成归档和 Bash 函数替身；不启动客体、挂载介质或运行 mkosi。"""

import hashlib
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "lib/kvm-live-guest.sh"
SOURCE = SCRIPT.read_text()
FUNCTIONS, ENTRY = SOURCE.split("\n[[ $0 == /mnt/pilot/guest.sh", 1)


class LiveGuestTests(unittest.TestCase):
    def test_entry_and_guards(self):
        subprocess.run(["/bin/bash", "-n", SCRIPT], check=True)
        for token in ("$EUID == 0", "$PPID == 1", "systemd-detect-virt --vm", "== kvm",
                      "/sys/class/tty/console/active", "trap failed EXIT"):
            self.assertIn(token, ENTRY)
        for token in ("exec </dev/null >/dev/null 2>&1", "/sys/class/net/*", "/sys/bus/pci/devices/*/class",
                      "/sys/bus/virtio/devices/*/device", "blockdev --getro /dev/sr0",
                      'blockdev --getro "$input") == 1', 'blockdev --getro "$output") == 0',
                      'blockdev --getsize64 "$output") == 2147483648', "== *,ro,*", "== *,nodev,*",
                      "== *,nosuid,*", "!= *,noexec,*", "env -i", "conv=notrunc,fsync"):
            self.assertIn(token, FUNCTIONS)
        self.assertNotRegex(SOURCE, r"\bsudo\b|apt-get|curl |wget |ssh |mkfs|/dev/vd[a-z]")

    def test_recipe_pins(self):
        config = runpy.run_path(str(ROOT / "lib/mkosi_build.py"))["config"]
        for distro in ("debian-13", "ubuntu-24.04"):
            for stage in ("baseline", "core"):
                digest = hashlib.sha256(config(stage, distro)).hexdigest()
                self.assertIn(f"stage={stage}; config={digest}", SOURCE)
        for name in ("system.ubuntu-24.04.lock", "kvm_noble_audit.py"):
            self.assertIn(hashlib.sha256((ROOT / "lib" / name).read_bytes()).hexdigest(), SOURCE)
        digest = hashlib.sha256((ROOT / "lib/mkosi-finalize.chroot").read_bytes()).hexdigest()
        self.assertIn(f'{digest} "$job/finalize.chroot"', SOURCE)
        probe = hashlib.sha256((ROOT / "lib/kvm_browser.py").read_bytes()).hexdigest()
        self.assertIn(f'{probe} "$dir/probe.py"', SOURCE)

    def test_offline_browser_version_gate(self):
        app = runpy.run_path(str(ROOT / "assets/apps/provision.py"))
        script = (ROOT / "lib/mkosi-finalize.chroot").read_text()
        smoke = script.split('elif [[ $phase == restore ]]; then', 1)[1].split("\nfi\n", 1)[0]
        version = app["LIGHTPANDA_VERSION"]
        for token in (app["UPSTREAM_SHA256"]["lightpanda"], "--reuid=65534 --regid=65534 --clear-groups",
                      "--no-new-privs --bounding-set=-all", "LIGHTPANDA_DISABLE_TELEMETRY=true",
                      f"printf '{version}\\n'", '\"$smoke/lightpanda\" version'):
            self.assertIn(token, smoke)
        self.assertLess(smoke.index("sha256sum --check"), smoke.index("/usr/bin/setpriv"))
        self.assertIn(f"lightpanda_version={version} guest_smoke=ok", (ROOT / "lib/kvm_live.py").read_text())

    def simulate(self, fault="", phase="baseline", noble=False):
        parent = ROOT / ".tmp"
        parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as temp:
            work = Path(temp)
            (work / "out").mkdir()
            if noble:
                (work / "keyring").touch()
                src = work / "payload/build"
                src.mkdir(parents=True)
                (src / "system.ubuntu-24.04.lock").touch()
                if fault == "mixed":
                    (src / "system.lock").touch()
            archive = work / "out" / ("baseline.tar.gz" if phase == "baseline" else "core.tar.gz")
            if fault == "link":
                archive.symlink_to("../file")
            (work / "file" if fault == "link" else archive).write_bytes(b"fake")
            # 除 Bash 内建命令外没有可执行路径；用独立描述符捕获白名单状态及调用顺序。
            harness = r"""
PATH=/nonexistent
work=$1 job=$1 fault=$2 phase=$3
report() { printf '%s\n' "$1" >&3; }
cat() { printf '%s\n' "$phase"; }
mkdir() { :; }
mount() { [[ $fault != workspace ]]; }
tar() { printf 'extract %s\n' "$*" >&4; [[ $fault != base ]]; }
inspect() { echo "metadata $3" >&4; [[ $fault != capabilities ]]; }
install() { :; }
env() {
    echo browser >&4
    echo private >&2
    case "$fault" in
        connect) return 85 ;;
        timeout) return 124 ;;
    esac
}
cmp() { [[ $fault != keyring ]]; }
mk() {
    printf '%s\n' "$*" >&4
    printf 'private log\n' >&2
    case "$*" in
        --version) echo 'mkosi 26'; [[ $fault != version ]] ;;
        *) echo 'private log'; [[ $fault != "$2" ]] ;;
    esac
}
stat() {
    if [[ $2 == %h ]]; then echo 1
    elif [[ $fault == size ]]; then echo 2147483648
    else echo 4; fi
}
sha256sum() {
    if [[ $1 == --check ]]; then
        read -r line
        if [[ $line != */probe.py ]]; then read -r line; fi
        [[ $fault != recipe ]]
    elif [[ $fault == digest ]]; then echo 'private log'
    else printf '%064d  file\n' 0; fi
}
dd() { echo dd >&4; [[ $fault != write ]]; }
step=recipe
trap failed EXIT
recipe
build
"""
            functions = FUNCTIONS.replace("/usr/bin/python3 -IBS", "inspect").replace(
                "ring=/usr/share/keyrings/ubuntu-archive-keyring.gpg", "ring=$work/keyring")
            result = subprocess.run(
                ["/bin/bash", "-c", "exec 3>&1 4>&2\n" + functions + harness, "synthetic", temp, fault, phase],
                env={}, capture_output=True, text=True, timeout=5,
            )
            self.assertNotIn("private", result.stdout + result.stderr)
            result.stderr = result.stderr.replace(temp, "/mnt/pilot/job")
            return result

    def test_noble_import_before_mkosi(self):
        for phase, kind in (("baseline", "wsl"), ("restore", "baseline")):
            result = self.simulate(phase=phase, noble=True)
            self.assertEqual(result.returncode, 0, result)
            lines = result.stderr.splitlines()
            self.assertIn("--numeric-owner", lines[1])
            self.assertIn("--xattrs-include=*", lines[1])
            for initial in ("", "./"):
                self.assertIn("--exclude=" + initial + "dev/*", lines[1])
            self.assertEqual(lines[2], "metadata " + kind)
            self.assertTrue(lines[3].endswith(" summary"))
        for fault in ("mixed", "base", "capabilities", "keyring"):
            result = self.simulate(fault=fault, noble=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(" summary", result.stderr)
            self.assertEqual(result.stdout, "KVM_LIVE ERROR " + ("recipe" if fault == "mixed" else "base") + "\n")

    def test_summary_before_build_and_write(self):
        for phase, stage in (("baseline", "baseline"), ("restore", "core")):
            result = self.simulate(phase=phase)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, f"KVM_LIVE OK {stage} 4 {'0' * 64}\n")
            steps = ["--version", "--directory=/mnt/pilot/job summary", "--directory=/mnt/pilot/job build"]
            self.assertEqual(result.stderr.splitlines(), steps + (["browser"] if stage == "core" else []) + ["dd"])

    def test_browser_failure_blocks_export(self):
        for fault, stage in (("connect", "browser_85"), ("timeout", "browser")):
            result = self.simulate(fault, phase="restore")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, f"KVM_LIVE ERROR {stage}\n")
            self.assertNotIn("dd\n", result.stderr)

    def test_fail_closed(self):
        for fault in ("recipe", "version", "workspace", "summary", "build", "size", "link", "digest", "write"):
            with self.subTest(fault=fault):
                result = self.simulate(fault)
                self.assertNotEqual(result.returncode, 0)
                expected = "archive" if fault in ("size", "link", "digest") else fault
                self.assertEqual(result.stdout, f"KVM_LIVE ERROR {expected}\n")
                if fault != "write":
                    self.assertNotIn("dd\n", result.stderr)
                if fault == "summary":
                    self.assertNotIn(" build", result.stderr)
        self.assertEqual(self.simulate(phase="unknown").stdout, "KVM_LIVE ERROR recipe\n")
