"""双发行版三档出厂归档；只使用合成制品和临时 RootFS。"""

import os
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_image


DISTROS = ("debian-13", "ubuntu-24.04")
PROFILES = ("core", "agent", "full")


class ProfileImageTests(unittest.TestCase):
    def test_delivery_debugging_and_upgrade_scope(self):
        for distro in DISTROS:
            for profile in PROFILES:
                with self.subTest(distro=distro, profile=profile):
                    image = runpy.run_path(str(test_image.IMAGE), init_globals={"DISTRO": distro, "PROFILE": profile})
                    files = image["delivery_files"]()
                    detail = files["files/发行版说明.md"].decode()
                    wizard = files["Prepare-WSL.ps1"].decode("utf-8-sig")
                    self.assertEqual(detail.count("Lightpanda"), 1)
                    self.assertEqual(detail.count("F12"), 1)
                    self.assertIn("localhostForwarding=true", detail)
                    if profile == "full":
                        self.assertIn("更新受管命令、Zsh 和用户单元", wizard)
                    else:
                        self.assertNotIn("沙箱", detail)
                        self.assertIn(f"离线升级同发行版 {profile} 档的系统命令", wizard)
                        self.assertNotIn("更新受管命令、Zsh", wizard)

    def samples(self, profiles=PROFILES):
        test_image.TMP.mkdir(exist_ok=True)
        for distro in DISTROS:
            for profile in profiles:
                with tempfile.TemporaryDirectory(prefix="profile-archive.", dir=test_image.TMP) as tmp:
                    module = runpy.run_path(str(test_image.IMAGE), init_globals={"DISTRO": distro, "PROFILE": profile})
                    image = SimpleNamespace(**module)
                    fixture = test_image.ImageTests()
                    fixture.base = Path(tmp)
                    fixture.fixture(image)
                    for path in (fixture.root / "usr/local").rglob("*"):
                        if not path.is_symlink() and path.is_dir():
                            path.chmod(0o755)
                    yield image, fixture

    def test_pack_verify_and_mismatched_profiles(self):
        for image, f in self.samples():
            suffix = "" if image.FULL else "-" + image.PROFILE
            self.assertEqual((f.root / image.MARKER).read_text(), f"{image.SLUG}-v1{suffix}\n")
            f.assertSuccessful(f.pack())
            f.assertSuccessful(f.invoke("verify", f.archive))
            if image.DISTRO == "ubuntu-24.04":
                f.assertSuccessful(f.invoke("reuse", "--archive", f.archive, "--sha256", image.digest(f.archive),
                                            "--output", f.base / "reused"))
            for other in set(PROFILES) - {image.PROFILE}:
                with patch.object(f, "profile", other):
                    wrong = f.invoke("verify", f.archive)
                self.assertEqual(wrong.returncode, 1, wrong.stderr)
                self.assertNotIn("Traceback", wrong.stderr)
                self.assertNotIn("制品摘要不符", wrong.stderr)
                f.put(image.MARKER, f"{image.SLUG}-v1" + ("" if other == "full" else "-" + other) + "\n")
                with self.assertRaisesRegex(ValueError, "独立 RootFS"):
                    image.check_marker(f.root)

    def test_missing_and_privileged(self):
        for image, f in self.samples():
            group = f.root / "etc/group"
            original = group.read_text()
            group.write_text(original.replace("sudo:x:27:", "sudo:x:27:agent"))
            self.assertIn("sudo", f.pack().stderr)
            group.write_text(original)
            path = image.AGENT + ".local/bin/" + {"core": "mise", "agent": "opencode", "full": "magpie"}[image.PROFILE]
            (f.root / path).unlink()
            self.assertIn(path, f.pack().stderr)
            self.assertFalse(f.out.exists())

    def test_lean_rejects_leaks_and_tampering(self):
        for image, f in self.samples(("core", "agent")):
            leaks = [image.AGENT + ".local/bin/magpie", image.UNIT_PATH + "paseo.service",
                     image.AGENT + ".config/opencode/skills/extra", image.TEAM["BUNDLE"],
                     image.TEAM["OPTIONAL"] + "mihomo", image.TEAM["LIB"] + "memory_policy.py"]
            if image.PROFILE == "core":
                leaks.extend([image.AGENT + ".local/bin/opencode", image.AGENT + ".local/libexec/rtk/rtk",
                              image.TEAM["OPTIONAL"] + "codex"])
            for name in leaks:
                with self.subTest(leak=name):
                    path = f.root / name
                    f.put(name, "leak")
                    result = f.pack()
                    path.unlink()
                    for parent in path.parents:
                        if any(parent.iterdir()):
                            break
                        parent.rmdir()
                    self.assertIn("档不允许此组件", result.stderr)
            (f.root / image.INIT).chmod(0o777)
            self.assertIn(image.INIT, f.pack().stderr)
            (f.root / image.INIT).chmod(0o755)
            binding = f.root / image.WINDOWS_BIND
            original = binding.read_text()
            self.assertIn(image.MARKER_TEXT.rstrip(), original)
            binding.write_text(original.replace(image.MARKER_TEXT.rstrip(), image.SLUG + "-v1"))
            self.assertIn(image.WINDOWS_BIND, f.pack().stderr)
            binding.write_text(original)
            if image.PROFILE == "agent":
                codex = image.TEAM["OPTIONAL"] + "codex"
                f.put(codex, "tampered")
                self.assertIn(codex, f.pack().stderr)
            self.assertFalse(f.out.exists())

    def test_no_environment_selection(self):
        with patch.dict(os.environ, AGENT_PROFILE="core", AGENT_DISTRO="ubuntu-24.04"):
            default = runpy.run_path(str(test_image.IMAGE))
        self.assertEqual((default["DISTRO"], default["PROFILE"]), ("debian-13", "full"))
        self.assertEqual(default["TEAM_FILES"], test_image.image.TEAM_FILES)
        with self.assertRaises(ValueError):
            runpy.run_path(str(test_image.IMAGE), init_globals={"PROFILE": "invalid"})

    def test_lean_node_entrypoints(self):
        for image, f in self.samples(("core", "agent")):
            link = f.root / image.NODE_HOME / "bin/npm"
            target = link.resolve(strict=True)
            target.chmod(0o655)
            self.assertIn("属主执行权限", f.pack().stderr)
            target.chmod(0o755)
            link.unlink()
            self.assertIn("bin/npm", f.pack().stderr)
            link.symlink_to("../bin/node")
            self.assertIn("bin/npm", f.pack().stderr)
            link.unlink()
            link.symlink_to(image.LEAN_LINKS[image.NODE_HOME + "bin/npm"])
            target.unlink()
            self.assertIn("npm-cli.js", f.pack().stderr)
