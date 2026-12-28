"""用微型 RootFS 和命名空间替身验证系统缓存；真实执行快照校验、归档和解包。"""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
TMP = PROJECT / ".tmp"
BUILD = r'''
source "$1"
shift
require_host() { :; }
sha256sum() {
  if [[ $FAIL == recipe && ${1:-} == -- ]]; then return 1; fi
  command sha256sum "$@"
}
unshare() {
  shift 7
  local root=$4 inputs=$5 project=$6 phase=$7
  printf '阶段:%s\n' "$phase"
  [[ $1 == /bin/bash && $2 == "$project/lib/base.sh" && $3 == --namespace ]]
  case $phase in
    system)
      [[ -z $inputs && ! -e $project/assets/apps && -f $root/base ]]
      [[ $FAIL != system ]] || return 42
      mkdir -p "$root/usr/bin" "$root/var/log"
      printf '%s' "$VERSION" > "$root/usr/bin/system"
      chmod 751 "$root/usr/bin/system"
      ln -s system "$root/usr/bin/link"
      touch "$root/var/log/private"
      if [[ $FAIL == dirty ]]; then mkdir -p "$root/home/agent"; fi
      ;;
    apps)
      [[ $FAIL != apps ]] || return 43
      [[ -x $root/usr/bin/system && -L $root/usr/bin/link && ! -e $root/home/agent ]]
      mkdir -p "$root/home/agent"
      cat "$inputs/app" "$project/assets/apps/skills" > "$root/home/agent/content"
      ;;
    *) return 44 ;;
  esac
}
main "$@"
'''


class SystemCacheTests(unittest.TestCase):
    def setUp(self):
        TMP.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=TMP, prefix="agent-system-cache.")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.project = self.work / "project"
        for leaf in ("build.sh", "lib/base.sh", "lib/system-cache.sh", "lib/provision-apps.sh",
                     "assets/base/policy-rc.d", "assets/base/debian.sources"):
            target = self.project / leaf
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PROJECT / leaf, target)
        self.skills = self.project / "assets/apps/skills"
        self.skills.parent.mkdir()
        self.skills.write_text("skills")
        self.inputs = self.work / "input files"
        self.inputs.mkdir()
        (self.inputs / "app").write_text("one")
        self.base = self.work / "base.tar"
        with tarfile.open(self.base, "w") as archive:
            archive.add(self.inputs / "app", arcname="base")
        self.cache = self.work / "cache dir"
        self.output = self.work / "output"

    def build(self, mode=None, *, fail="", version="v1", docker="official", error=None):
        args = ["--inputs", self.inputs, "--rootfs", self.output,
                "--base", self.base, "--base-sha256", hashlib.sha256(self.base.read_bytes()).hexdigest(),
                "--system-cache", self.cache]
        if mode:
            args.extend(["--system-cache-mode", mode])
        result = subprocess.run(
            ["/bin/bash", "-c", BUILD, "test", self.project / "build.sh", *args],
            cwd=self.work, text=True, capture_output=True, timeout=15,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "VERSION": version,
                 "FAIL": fail, "DEBIAN13_AGENT_DOCKER_SOURCE": docker},
        )
        log = result.stdout + result.stderr
        self.assertFalse(list(self.work.glob(".debian13-agent-build.*")), log)
        self.assertFalse(list(self.cache.glob(".system-build.*")), log)
        self.assertEqual(log.count("RESULT"), 1, log)
        if error:
            self.assertNotEqual(result.returncode, 0, log)
            self.assertIn(error, log)
            self.assertFalse(self.output.exists())
        else:
            self.assertEqual(result.returncode, 0, log)
        return [line for line in result.stdout.splitlines() if line.startswith("阶段:")]

    def test_miss_then_hit_always_installs_current_apps(self):
        self.assertEqual(self.build(), ["阶段:system", "阶段:apps"])
        archive, = self.cache.glob("*/*.tar.gz")
        with tarfile.open(archive) as system:
            names = system.getnames()
            self.assertIn("./usr/bin/system", names)
            self.assertNotIn("./var/log/private", names)
            self.assertNotIn("./home/agent", names)
        shutil.rmtree(self.output)
        self.skills.write_text("updated")
        (self.inputs / "app").write_text("two")
        (self.project / "assets/base/zshrc").write_text("new config")
        self.assertEqual(self.build(fail="system"), ["阶段:apps"])
        self.assertEqual((self.output / "home/agent/content").read_text(), "twoupdated")
        self.assertEqual((self.output / "usr/bin/system").stat().st_mode & 0o777, 0o751)
        self.assertTrue((self.output / "usr/bin/link").is_symlink())

    def test_only_never_populates_and_system_changes_invalidate(self):
        self.assertEqual(self.build("only", error="未命中"), [])
        self.assertFalse(self.cache.exists())
        self.build()
        shutil.rmtree(self.output)
        self.assertEqual(self.build("only", docker="aliyun", error="未命中"), [])
        for path in (self.base, self.project / "lib/base.sh", self.project / "assets/base/debian.sources",
                     self.project / "assets/base/policy-rc.d"):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.assertEqual(self.build("only", error="未命中"), [])
                path.write_bytes(original)
        self.assertEqual(self.build("only"), ["阶段:apps"])

    def test_failed_refresh_preserves_cache_and_explicit_refresh_replaces_it(self):
        self.build()
        shutil.rmtree(self.output)
        self.assertEqual(self.build("refresh", fail="system", error="退出码 42"), ["阶段:system"])
        self.assertEqual(self.build("only"), ["阶段:apps"])
        self.assertEqual((self.output / "usr/bin/system").read_text(), "v1")
        shutil.rmtree(self.output)
        self.assertEqual(self.build("refresh", version="v2"), ["阶段:system", "阶段:apps"])
        shutil.rmtree(self.output)
        self.assertEqual(self.build("only"), ["阶段:apps"])
        self.assertEqual((self.output / "usr/bin/system").read_text(), "v2")

    def test_no_network_fallback_or_overwrite_on_corruption(self):
        self.build()
        shutil.rmtree(self.output)
        archive, = self.cache.glob("*/*.tar.gz")
        archive.write_bytes(b"bad")
        self.assertEqual(self.build(error="SHA-256 不匹配"), [])
        self.assertEqual(archive.read_bytes(), b"bad")
        manifest = archive.parent / "current"
        manifest.write_text("0" * 64 + ":" + archive.name[:64])
        self.assertEqual(self.build(error="清单不匹配"), [])
        manifest.unlink()
        self.assertEqual(self.build(error="缺少有效清单"), [])

    def test_only_clean_completed_system_is_cached_even_when_app_fails(self):
        self.assertEqual(self.build(fail="dirty", error="非预期路径"), ["阶段:system"])
        self.assertFalse(list(self.cache.iterdir()))
        self.assertEqual(self.build(fail="apps", error="退出码 43"), ["阶段:system", "阶段:apps"])
        self.assertEqual(self.build("only"), ["阶段:apps"])

    def test_cache_must_not_create_output(self):
        self.cache = self.output / "cache"
        self.assertEqual(self.build(error="RootFS 输出"), [])

    def test_bad_recipe_hash_stops_before_lookup(self):
        self.assertEqual(self.build(fail="recipe", error="配方摘要计算失败"), [])
        self.assertFalse(self.cache.exists())

    def test_cache_key_cannot_occupy_rootfs_output(self):
        self.build()
        entry, = self.cache.iterdir()
        shutil.rmtree(self.output)
        self.cache = self.work / "other"
        self.cache.mkdir()
        self.output = self.cache / entry.name
        self.assertEqual(self.build(error="输出与系统缓存条目冲突"), [])


if __name__ == "__main__":
    unittest.main()
