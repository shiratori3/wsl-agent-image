"""离线检查发行版锁、各容器的隔离边界和失败时的发布行为。"""

import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SOURCES = ("assets", "docs", "files", "lib", "build.sh", "components.lock.json", "image.py",
           "prepare_components.py", "prepare_skills.py", "update_packages.py", "Prepare-WSL.bat", "Prepare-WSL.ps1")
PLUGIN = ("lib/app_inputs.py", "assets/apps/provision.py", "assets/apps/magpie-plugins.lock.json")
LINUX = (*PLUGIN, "components.lock.json", "prepare_components.py", "prepare_skills.py",
         "assets/apps/magpie-skills.lock.json", "lib/reproduce.py", "lib/targets.py", "lib/noble_tools.py",
         "lib/system.lock", "lib/system.ubuntu-24.04.lock",
         *(f"lib/app-locks/{app}/{file}" for app in ("dsh", "paseo") for file in ("package.json", "package-lock.json")))
WINDOWS = ("Prepare-WSL.ps1", "update_packages.py", "files/packages.json", "files/zed.ubuntu-24.04.json",
           "assets/zed/settings.json", "assets/setup/managed.py", "assets/apps/magpie-skills.lock.json",
           "lib/windows_assets.py", "lib/delivery_docs.py", "lib/upgrade_payload.py", "lib/targets.py",
           "lib/team.py", "lib/official_history.py")
SPEC = importlib.util.spec_from_file_location("reproduce", PROJECT / "lib/reproduce.py")
reproduce = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reproduce)


class ReproductionTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="reproduce-")))
        self.project = self.root / "project"
        self.project.mkdir()
        for name in SOURCES:
            if (PROJECT / name).is_dir():
                shutil.copytree(PROJECT / name, self.project / name, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copyfile(PROJECT / name, self.project / name)

    def test_locked_system_sources(self):
        names = {}
        downloads = {}
        for line in (PROJECT / "lib/system.lock").read_text().splitlines():
            name, version, arch, mark, digest, url = line.split()
            self.assertNotIn(name, names)
            self.assertRegex(name, r"^[a-z0-9][a-z0-9+.-]+$")
            self.assertIn(arch, ("amd64", "all"))
            self.assertIn(mark, ("auto", "manual"))
            names[name] = version
            if digest == "-":
                self.assertEqual(url, "-")
            else:
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                self.assertRegex(url, r"^https://(snapshot\.debian\.org/file/[0-9a-f]{40}|"
                                      r"download\.docker\.com/linux/debian/dists/trixie/pool/stable/amd64/[^/]+\.deb)$")
                downloads[name] = digest
        self.assertEqual((len(names), len(downloads)), (256, 124))
        self.assertEqual(names["just"], "1.40.0-1+b1")
        self.assertFalse({"chromium", "chromium-common", "chromium-sandbox", "libopenh264-8", "mousepad"} & names.keys())
        self.assertIn("libatomic1", names)
        self.assertEqual(names["docker-ce"], "5:29.10.2-1~debian.13~trixie")

        def get(cache, name, url, digest):
            self.assertTrue(url.startswith("https://"))
            path = cache / name
            path.write_text(digest)
            return path

        with patch.object(reproduce, "obtain", get):
            reproduce.system(self.root, self.root)
        self.assertEqual({p.stem: p.read_text() for p in (self.root / "system").glob("*.deb")}, downloads)

    def locked(self, payload=b"good", installed="test 1 amd64 installed"):
        system = self.root / "system"
        system.mkdir()
        (system / "test.deb").write_bytes(payload)
        (system / "extra.deb").write_bytes(b"not requested")
        sha = hashlib.sha256(b"good").hexdigest()
        (self.root / "system.lock").write_text(f"test 1 amd64 auto {sha} https://example.invalid/test\n")
        return subprocess.run(["bash", "-euc", r'''
source "$1"
BUILD=$2 INPUTS=$2
configure_debian_sources() { :; }
configure_docker_source() { :; }
apt-get() { echo "apt $*"; }
apt-mark() { :; }
systemctl() { :; }
dpkg-query() { echo "$installed"; }
install_locked_system
''', "test", PROJECT / "lib/base.sh", self.root],
            env={"PATH": "/usr/bin:/bin", "installed": installed}, capture_output=True, text=True)

    def test_noble_system_and_tools_use_separate_caches(self):
        cache = self.root / "cache"
        inputs = self.root / "inputs"
        inputs.mkdir()
        calls = []

        def get(directory, name, url, digest):
            calls.append((directory, name, url, digest))
            directory.mkdir(exist_ok=True, parents=True)
            path = directory / name
            path.write_text(digest)
            return path

        distro = "ubuntu-24.04"
        tools = reproduce.runpy.run_path(str(PROJECT / "lib/noble_tools.py"))
        # 用摘要文本代替所有制品，复制后必须在复核独立工具归档摘要时停止。
        with (patch.object(reproduce, "obtain", get), contextlib.redirect_stdout(io.StringIO()),
              self.assertRaisesRegex(ValueError, "工具归档 SHA-256 不符")):
            reproduce.system(inputs, cache / "system", distro)
        key = reproduce.TARGETS["target"](distro)["docker_key"]
        self.assertEqual(calls[0], (cache / "system", "docker.asc", "https://download.docker.com/linux/ubuntu/gpg", key))
        self.assertEqual((inputs / "system/docker.asc").read_text(), key)
        expected = [(name, sha, url) for name, _, _, _, sha, url in
                    (row.split() for row in reproduce.TARGETS["system_lock"](distro)) if sha != "-"]
        offset = len(expected) + 1
        self.assertEqual(calls[1:offset], [(cache / "system", sha + ".deb", url, sha) for _, sha, url in expected])
        self.assertEqual({p.stem: p.read_text() for p in (inputs / "system").glob("*.deb")},
                         {name: sha for name, sha, _ in expected})
        self.assertEqual(calls[offset:], [(cache / "tools", t.filename, t.url, t.archive_sha)
                                         for t in tools["LOCK"].values()])
        self.assertEqual({p.name: p.read_text() for p in (inputs / "tools").iterdir()},
                         {t.filename: t.archive_sha for t in tools["LOCK"].values()})

    def test_installs_only_locked_packages(self):
        result = self.locked()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("test.deb", result.stdout)
        self.assertNotIn("extra.deb", result.stdout)

    def test_edited_deb_stops_before_apt(self):
        result = self.locked(b"changed")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("apt ", result.stdout)
        self.assertIn("摘要不符", result.stderr)

    def test_rejects_changed_package_set(self):
        result = self.locked(installed="test 2 amd64 installed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("版本锁不符", result.stderr)

    def pipeline(self, fail="", *, full=False, offline=False, args=None):
        if args is None:
            args = ["--reproduce-full" if full else "--reproduce", self.root / "new output"]
            if offline:
                args.append("--windows-offline")
        return subprocess.run(["bash", "-euc", r'''
source "$1"
shift
mktemp() {
  if [[ $fail == identity && ${!#} == *".agent-output."* ]]; then
    mkdir "$PWD/unrelated"
    ln -s "$PWD/unrelated" "$PWD/.agent-output.fixture"
    echo "$PWD/.agent-output.fixture"
  else
    command mktemp "$@"
  fi
}
rm() {
  if [[ $fail == denied && ${!#} == "$repro_stage" ]]; then return 1; fi
  command rm "$@"
}
replace_dir() {
  mv "$1" "$PWD/kept-$fail"
  echo keep > "$PWD/kept-$fail/unrelated"
  ln -s "$PWD/kept-$fail" "$1"
}
docker() {
  printf '%s\n' "$*" >> "$log"
  if [[ $* == *"unshare --mount"* ]]; then
    case "$fail" in
      cache) replace_dir "$repro_cache" ;;
      windows-cache) replace_dir "$repro_windows_cache" ;;
      assets) replace_dir "$repro_work/assets" ;;
      probe-*)
        # 用真实的两段容器脚本配合替身，不调用 unshare、挂载或访问宿主 /tmp。
        while [[ $# -gt 0 && $1 != bash ]]; do shift; done
        [[ $1 == bash && $2 == -ec && $4 == probe && $5 == unshare ]] || return 92
        local entry=$3
        shift 12
        [[ $1 == bash && $2 == -ec && $4 == preflight ]] || return 93
        (
          cd "$project" || exit 94
          mount() { [[ $fail != "probe-$2" ]] || return 32; }
          mkdir() { [[ $* == /tmp/proc ]]; }
          mknod() { return 23; }
          export -f mount mkdir mknod
          command bash -ec "$entry" probe "$@"
        )
        return $?
        ;;
    esac
    [[ $fail != preflight ]] || return 19
  elif [[ $* == *"windows_assets.py prepare"* ]]; then
    [[ $fail != prepare ]] || return 16
    mkdir "$repro_work/assets/windows"
    case "$fail" in
      linux) replace_dir "$repro_work/linux" ;;
      lock) mv "$repro_cache" "$PWD/kept-lock"; mkdir "$repro_cache" ;;
    esac
  elif [[ $* == *"lib/reproduce.py"* ]]; then
    mkdir "$linux_work/better-paseo"
    if [[ $fail == windows ]]; then replace_dir "$repro_work/assets/windows"; fi
    if [[ $fail == replaced ]]; then
      mv "$repro_work" "$PWD/original-work"
      mkdir "$repro_work"
      echo keep > "$repro_work/unrelated"
      mv "$repro_stage" "$PWD/original-stage"
      ln -s "$PWD/original-stage" "$repro_stage"
      echo keep > "$PWD/original-stage/unrelated"
    fi
    [[ $fail != first ]] || return 17
  elif [[ $* == *"lib/app_inputs.py compile-plugin"* ]]; then
    [[ $fail != plugin ]] || return 22
  elif [[ $* == *"lib/app_inputs.py finish"* ]]; then
    [[ $fail != finish ]] || return 24
  elif [[ $* == *"--locked-system"* ]]; then
    # 用替身执行装配脚本的实际分支，绝不访问宿主的 /out、/work 或 /tmp/rootfs。
    while [[ $1 != -ec ]]; do shift; done
    shift
    local script=$1
    shift
    local slug=${!#} product=$repro_stage/${!#}
    (
      bash() { [[ $fail != second ]] || return 18; }
      python3() {
        echo "$4" >> "$log.steps"
        case $4 in
          pack) mkdir -p "$product/files"; echo ok > "$product/files/$slug.tar.gz" ;;
          attach) touch "$product/files/attached" ;;
          verify) : ;;
          *) return 90 ;;
        esac
        [[ $fail != "$4" ]] || return 20
      }
      chown() {
        echo chown >> "$log.steps"
        if [[ $fail == race ]]; then echo original > "$output"; fi
        if [[ $fail == signal ]]; then kill -TERM "$caller"; fi
        [[ $fail != chown ]] || return 21
      }
      rm() {
        [[ $* == "-rf --one-file-system -- /out/$slug" ]] || return 92
        command rm -rf -- "$product"
      }
      export product slug caller=$$
      export -f bash python3 chown rm
      command bash -ec "$script" "$@"
    )
    if [[ $fail == denied ]]; then return 23; fi
    if [[ $fail == swap ]]; then
      mv "$repro_stage" "$PWD/original-stage"
      mkdir -p "$repro_stage/debian13-agent"
      echo keep > "$repro_stage/debian13-agent/unrelated"
    fi
  else
    return 91
  fi
}
export output="$PWD/new output"
main "$@"
''', "test", self.project / "build.sh", *args], cwd=self.root,
            env={"PATH": "/usr/bin:/bin", "fail": fail, "log": str(self.root / "log"), "HTTPS_PROXY": ""},
            capture_output=True, text=True, timeout=5)

    def test_clean_checkout_and_container_boundaries(self):
        result = self.pipeline()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "new output/files/debian13-agent.tar.gz").read_text(), "ok\n")
        log = (self.root / "log").read_text()
        preflight, first, plugin, finish, second = log.split("\nrun ")
        self.check_plugin_stage(plugin, finish)
        self.assertIn("unshare --mount", preflight)
        self.assertIn("--network none", preflight)
        self.assertIn("@sha256:", second)
        self.assertIn("--user ", first)
        self.assertIn("-e HTTPS_PROXY", first)
        self.assertNotIn("SYS_ADMIN", first)
        self.assertIn("--network none", second)
        self.assertIn("--locked-system", second)
        self.assertIn("dst=/work,readonly", second)
        self.assertNotIn("HTTPS_PROXY", second)
        self.assertIn("image.py verify", second)
        self.assertNotIn("windows_assets.py prepare", log)
        self.assertNotIn("-windows,", first)
        self.assertNotIn("dst=/windows", second)
        self.assertFalse(list((self.project / ".tmp").glob("*-windows")))
        self.assertEqual((self.root / "log.steps").read_text().splitlines(), ["pack", "verify", "chown"])
        self.assertNotEqual(self.pipeline().returncode, 0)
        self.assertEqual((self.root / "log").read_text(), log)

    def test_interrupted_build_never_publishes(self):
        for failure, status in (("preflight", 1), ("first", 17), ("plugin", 22), ("finish", 24), ("second", 18)):
            with self.subTest(failure=failure):
                result = self.pipeline(failure)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertFalse((self.root / "new output").exists())
                self.assertFalse(list(self.root.glob(".agent-output.*")))
                self.assertFalse(list((self.project / ".tmp").glob("agent-reproduce.*")))
                self.assertIn("RESULT 失败", result.stdout)
                if failure == "preflight":
                    self.assertNotIn("lib/reproduce.py", (self.root / "log").read_text())
                    self.assertIn("SEED_PREFLIGHT_EXIT=19\n", result.stderr)
                    self.assertNotIn("SEED_PREFLIGHT_STEP=", result.stdout)

    def test_preflight_reports_last_probe_without_changing_failure_contract(self):
        steps = ["namespace", "assets", "tmpfs", "proc", "mknod"]
        for failure, code in (("tmpfs", 32), ("proc", 32), ("mknod", 23)):
            with self.subTest(failure):
                result = self.pipeline("probe-" + failure, args=["--build-baseline", self.root / "baseline"])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("SEED_")],
                                 ["SEED_PREFLIGHT_STEP=" + step for step in steps[:steps.index(failure) + 1]])
                self.assertEqual(result.stderr.count(f"SEED_PREFLIGHT_EXIT={code}\n"), 1)
                self.assertNotIn("START 2/3", result.stdout)
                self.assertFalse((self.root / "baseline").exists())

    def test_full_arguments(self):
        help_text = self.pipeline(args=["--help"]).stdout
        self.assertIn("--reproduce-full", help_text)
        self.assertIn("--windows-offline", help_text)
        self.assertIn(".tmp/debian13-agent-reproduce-windows/", help_text)
        self.assertIn(".tmp/debian13-agent-reproduce-root-windows/", help_text)
        self.assertIn("RootFS", help_text)
        for args in (["--reproduce-full"], ["--reproduce-full", "--windows-offline"],
                     ["--reproduce-full", "out", "--offline"],
                     ["--reproduce-full", "out", "--windows-offline", "--windows-offline"],
                     ["--reproduce", "out", "--windows-offline"],
                     ["--reproduce", "--distro"], ["--reproduce", "--distro=ubuntu-24.04"]):
            with self.subTest(args=args):
                self.assertEqual(self.pipeline(args=args).returncode, 2)
        self.assertFalse((self.root / "log").exists())

    def test_no_baseline_under_writable_caches(self):
        for suffix in ("", "-windows", "-root", "-root-windows"):
            cache = self.project / ".tmp" / ("debian13-agent-reproduce" + suffix)
            cache.mkdir(parents=True)
            result = self.pipeline(args=["--build-baseline", cache / "layer"])
            self.assertIn("可写下载缓存必须隔离", result.stderr)
            self.assertFalse((self.root / "log").exists())

    def test_lean_assembly_only_receives_baseline_offline(self):
        # 替身仅走宿主预检，不执行容器内的归档恢复；真实解包另由基线往返测试覆盖。
        layer = runpy.run_path(str(self.project / "lib/baseline.py"))
        raw = layer["manifest"]("debian-13", "a" * 64)
        digest = hashlib.sha256(raw).hexdigest()
        baseline = self.root / "sealed"
        baseline.mkdir()
        (baseline / "baseline.json").write_bytes(raw)
        (baseline / "system.tar.gz").touch()
        args = ["--profile", "agent", "--baseline", baseline, "--baseline-sha256", digest,
                "--reproduce-full", self.root / "delivery", "--windows-offline"]
        for suffix in ("", "-windows"):
            cache = self.project / ".tmp" / ("debian13-agent-reproduce" + suffix)
            cache.mkdir(parents=True)
            moved = baseline.rename(cache / "sealed")
            result = self.pipeline(args=[*args[:3], moved, *args[4:]])
            self.assertIn("可写下载缓存必须隔离", result.stderr)
            self.assertFalse((self.root / "log").exists())
            moved.rename(baseline)
        result = self.pipeline(args=args)
        self.assertEqual(result.returncode, 0, result.stderr)
        preflight, windows, inputs, assembly = (self.root / "log").read_text().split("\nrun ")
        for command in (preflight, windows, inputs):
            self.assertNotIn(str(baseline), command)
        self.assertIn("lib/profiles.py", inputs)
        self.assertTrue(inputs.endswith("debian-13 agent apps"))
        self.assertIn("--network none", assembly)
        self.assertIn(f"src={baseline},dst=/baseline,readonly", assembly)
        self.assertIn(f"agent {digest} --reproduce-full", assembly)
        self.assertEqual((self.root / "log.steps").read_text().splitlines(), ["pack", "attach", "verify", "chown"])

    def check_sources(self, run, sources, extra_mounts):
        self.assertIn("--workdir /repo ", run)
        self.assertEqual(run.count("--mount type=bind,"), len(sources) + extra_mounts)
        for name in sources:
            self.assertIn(f"src={self.project}/{name},dst=/repo/{name},readonly", run)

    def test_project_link_cannot_expose_local_files(self):
        source = self.project / "lib/app-locks"
        source.rename(self.root / "private")
        source.symlink_to(self.root / "private")
        result = self.pipeline()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("挂载路径指向链接", result.stderr)
        self.assertFalse((self.root / "log").exists())

    def test_product_directory_and_source_mount(self):
        result = self.pipeline(args=["--distro", "debian-13", "--reproduce", self.root / "{product}-fixture"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "debian13-agent-fixture/files/debian13-agent.tar.gz").is_file())
        log = (self.root / "log").read_text()
        preflight, inputs, plugin, finish, assembly = log.split("\nrun ")
        self.check_sources(preflight, SOURCES, 0)
        self.check_sources(inputs, LINUX, 2)
        self.check_plugin_stage(plugin, finish)
        self.check_sources(assembly, SOURCES, 2)
        self.assertIn("check_local_assets assets", log)

    def test_ubuntu_locked_base_and_delivery(self):
        args = ["--distro", "ubuntu-24.04", "--reproduce", self.root / "{product}-fixture"]
        result = self.pipeline(args=args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("RESULT "), 1, result.stdout)
        self.assertTrue((self.root / "ubuntu2404-agent-fixture/files/ubuntu2404-agent.tar.gz").is_file())
        log = (self.root / "log").read_text()
        target = reproduce.TARGETS
        preflight, _, plugin, finish, _ = log.split("\nrun ")
        self.check_plugin_stage(plugin, finish)
        self.assertIn('bash build.sh --distro "$1" --check-target', preflight)
        self.assertIn('preflight ubuntu-24.04', preflight)
        self.assertIn(f"lib/reproduce.py {target['NOBLE_BASE']} {target['NOBLE_SHA256']} ubuntu-24.04", log)
        self.assertIn(f"build {target['NOBLE_SHA256']}", log)
        self.assertIn("--reproduce ubuntu-24.04 ubuntu2404-agent", log)
        self.assertIn(".tmp/ubuntu2404-agent-reproduce", log)
        self.assertNotIn("debian13-agent", log)
        self.assertNotIn("windows_assets.py prepare", log)
        self.assertEqual((self.root / "log.steps").read_text().splitlines(), ["pack", "verify", "chown"])

    def test_ubuntu_changed_lock_blocks_before_docker(self):
        (self.project / "lib/system.ubuntu-24.04.lock").write_bytes((PROJECT / "lib/system.lock").read_bytes())
        result = self.pipeline(args=["--distro", "ubuntu-24.04", "--reproduce", "out"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("摘要不符", result.stderr)
        self.assertFalse((self.root / "log").exists())

    def test_ubuntu_complete_reproduction(self):
        args = ["--distro", "ubuntu-24.04", "--reproduce-full", self.root / "{product}", "--windows-offline"]
        lock = self.project / "files/zed.ubuntu-24.04.json"
        original = lock.read_bytes()
        lock.write_bytes(original.replace(b"ubuntu2404-agent", b"debian13-agent"))
        rejected = self.pipeline(args=args)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("审核记录摘要不符", rejected.stderr)
        self.assertFalse((self.root / "log").exists())
        lock.write_bytes(original)
        result = self.pipeline(args=args)
        self.assertEqual(result.returncode, 0, result.stderr)
        _, windows, _, plugin, finish, assembly = (self.root / "log").read_text().split("\nrun ")
        self.check_plugin_stage(plugin, finish)
        self.assertIn(".tmp/ubuntu2404-agent-reproduce-windows", windows)
        self.assertIn("--network none", windows)
        self.assertIn("prepare --distro ubuntu-24.04", windows)
        self.assertIn("--reproduce-full ubuntu-24.04 ubuntu2404-agent", assembly)
        self.assertEqual((self.root / "log.steps").read_text().splitlines(), ["pack", "attach", "verify", "chown"])

    def check_plugin_stage(self, command, finish):
        self.assertIn("/better-paseo,dst=/work", command)
        self.assertTrue(command.endswith("lib/app_inputs.py compile-plugin"))
        self.assertEqual(finish, command.replace("/better-paseo,dst=/work", ",dst=/work")
                         .replace("compile-plugin", "finish"))
        self.assertIn("--network none", command)
        self.assertIn("--user ", command)
        self.assertIn("--cap-drop ALL --security-opt no-new-privileges", command)
        self.assertIn("lib/app_inputs.py", command)
        self.assertNotIn("HTTPS_PROXY", command)
        self.assertNotIn("dst=/cache", command)
        self.assertNotIn("dst=/windows", command)
        self.check_sources(command, PLUGIN, 1)

    def check_full(self, offline):
        result = self.pipeline(full=True, offline=offline)
        self.assertEqual(result.returncode, 0, result.stderr)
        preflight, windows, inputs, plugin, finish, assembly = (self.root / "log").read_text().split("\nrun ")
        self.check_plugin_stage(plugin, finish)
        self.assertIn("unshare --mount", preflight)
        self.assertIn("--network none", preflight)
        self.assertIn("--user ", windows)
        self.assertIn("--cap-drop ALL --security-opt no-new-privileges", windows)
        self.assertIn("-e HTTPS_PROXY", windows)
        cache, = (self.project / ".tmp").glob("*-windows")
        linux_cache = cache.with_name(cache.name.removesuffix("-windows"))
        self.assertTrue(linux_cache.is_dir())
        self.assertEqual(cache.stat().st_uid, linux_cache.stat().st_uid)
        self.assertIn(f"src={cache},dst=/cache/windows", windows)
        self.assertNotIn(f"src={linux_cache},", windows)
        self.assertIn("/assets,dst=/work", windows)
        self.assertNotIn("/linux,dst=/work", windows)
        self.assertNotIn("SYS_ADMIN", windows)
        self.assertEqual("--network none" in windows, offline)
        self.assertTrue(windows.endswith("python3 -I -B lib/windows_assets.py prepare --distro debian-13 --cache /cache/windows "
                                         "--output /work/windows" + (" --offline" if offline else "")))
        self.assertEqual(windows.replace(" --network none", "").split(" --mount ", 1)[0],
                         inputs.split(" --mount ", 1)[0])
        self.assertIn("lib/reproduce.py", inputs)
        self.assertIn(f"src={linux_cache},dst=/cache ", inputs)
        self.assertIn("/linux,dst=/work", inputs)
        self.assertNotIn("windows", inputs)
        self.assertNotIn("/assets,dst=/work", inputs)
        self.assertNotIn("--network none", inputs)
        self.check_sources(inputs, LINUX, 2)
        self.check_sources(windows, WINDOWS, 2)
        self.check_sources(assembly, SOURCES, 3)
        self.assertIn("--network none", assembly)
        self.assertIn("/linux,dst=/work,readonly", assembly)
        self.assertIn("/assets/windows,dst=/windows,readonly", assembly)
        self.assertNotIn("dst=/cache", assembly)
        self.assertIn('target=(--distro "$6" --profile "$3")', assembly)
        self.assertIn('lib/windows_assets.py attach --source /windows --delivery "$delivery" "${target[@]}"', assembly)
        self.assertEqual((self.root / "log.steps").read_text().splitlines(), ["pack", "attach", "verify", "chown"])
        self.assertTrue((self.root / "new output/files/attached").exists())
        self.assertIn("RESULT 成功；临时目录：已清理", result.stdout)
        self.assertFalse(list((self.project / ".tmp").glob("agent-reproduce.*")))
        self.assertFalse(list(self.root.glob(".agent-output.*")))

    def test_full_online(self):
        self.check_full(False)

    def test_full_windows_offline(self):
        self.check_full(True)

    def test_full_failure_and_signal(self):
        for failure, status in (("preflight", 1), ("prepare", 16), ("first", 17), ("second", 18),
                                ("pack", 20), ("attach", 20), ("verify", 20), ("chown", 21), ("signal", 143)):
            with self.subTest(failure=failure):
                (self.root / "log").unlink(missing_ok=True)
                result = self.pipeline(failure, full=True, offline=True)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertFalse((self.root / "new output").exists())
                self.assertFalse(list(self.root.glob(".agent-output.*")))
                self.assertFalse(list((self.project / ".tmp").glob("agent-reproduce.*")))
                self.assertIn("RESULT 失败；临时目录：已清理", result.stdout)
                log = (self.root / "log").read_text()
                if failure in ("preflight", "prepare"):
                    self.assertNotIn("lib/reproduce.py", log)
                if failure == "signal":
                    self.assertEqual(len(log.split("\nrun ")), 6)

    def test_unrecorded_stage_is_not_removed(self):
        result = self.pipeline("identity", full=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "log").exists())
        self.assertIn("无法记录暂存目录身份", result.stderr)
        self.assertIn("目录身份无法确认，未清理", result.stdout)
        self.assertTrue((self.root / ".agent-output.fixture").is_symlink())
        self.assertFalse(list((self.project / ".tmp").glob("agent-reproduce.*")))

    def check_mount_replacement(self, failure, runs, full=True):
        result = self.pipeline(failure, full=full, offline=full)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("身份不符", result.stderr)
        self.assertEqual(len((self.root / "log").read_text().split("\nrun ")), runs)
        self.assertFalse((self.root / "new output").exists())
        self.assertFalse(list(self.root.glob(".agent-output.*")))
        if failure != "lock":
            self.assertEqual((self.root / f"kept-{failure}/unrelated").read_text(), "keep\n")
        if failure in ("assets", "windows", "linux"):
            self.assertIn("目录身份无法确认，未清理", result.stdout)
        else:
            self.assertFalse(list((self.project / ".tmp").glob("agent-reproduce.*")))

    def test_original_linux_cache_replaced(self):
        self.check_mount_replacement("cache", 1, full=False)

    def test_windows_cache_replaced(self):
        self.check_mount_replacement("windows-cache", 1)

    def test_locked_cache_replaced_by_directory(self):
        self.check_mount_replacement("lock", 2)

    def test_assets_replaced(self):
        self.check_mount_replacement("assets", 1)

    def test_linux_workspace_replaced(self):
        self.check_mount_replacement("linux", 2)

    def test_prepared_windows_replaced(self):
        self.check_mount_replacement("windows", 3)

    def test_replaced_directories_are_not_mounted_or_removed(self):
        result = self.pipeline("replaced", full=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("--locked-system", (self.root / "log").read_text())
        work, = (self.project / ".tmp").glob("agent-reproduce.*")
        stage, = self.root.glob(".agent-output.*")
        self.assertTrue(stage.is_symlink())
        for directory in (work, stage):
            self.assertEqual((directory / "unrelated").read_text(), "keep\n")
            self.assertIn(f"目录身份无法确认，未清理：{directory}", result.stdout)
        self.assertFalse((self.root / "new output").exists())

    def test_replaced_stage_is_not_published(self):
        result = self.pipeline("swap", full=True)
        self.assertNotEqual(result.returncode, 0)
        stage, = self.root.glob(".agent-output.*")
        self.assertEqual((stage / "debian13-agent/unrelated").read_text(), "keep\n")
        self.assertIn("暂存目录身份不符，未发布", result.stderr)
        self.assertFalse((self.root / "new output").exists())

    def test_failed_cleanup_reports_residue_without_another_container(self):
        result = self.pipeline("denied", full=True)
        self.assertEqual(result.returncode, 23, result.stderr)
        log = (self.root / "log").read_text()
        self.assertEqual(len(log.split("\nrun ")), 6)
        self.assertNotIn("/out/*", log)
        stage, = self.root.glob(".agent-output.*")
        self.assertTrue((stage / "debian13-agent/files/attached").exists())
        self.assertIn(f"清理失败，请检查：{stage}", result.stdout)
        self.assertFalse((self.root / "new output").exists())

    def test_full_publish_race(self):
        result = self.pipeline("race", full=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "new output").read_text(), "original\n")
        self.assertFalse(list(self.root.glob(".agent-output.*")))
