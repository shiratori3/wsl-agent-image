"""在合成文件树中执行精简附件，复用原事务的非特权身份与系统命令替身。"""

from itertools import product
from unittest import TestCase
from unittest.mock import patch

import test_upgrade_commands as transaction
from test_upgrade_targets import DEBIAN, UBUNTU, PAYLOAD, unpack


class ProfileUpgrade(TestCase):
    def test_binding(self):
        for distro, expected in (
            (DEBIAN, "817c4242f2ebd67ccc7c46b079037e317ae0dd1b795b72df8a41cb9ef82fce31"),
            (UBUNTU, "2858cdceb46a8c25f753cce4f5cfa912108418ebad48ae102e9764eb753a1cee"),
        ):
            self.assertEqual(PAYLOAD["sha"](PAYLOAD["build"](distro, "full")), expected)
        seen = set()
        for distro, profile in product((DEBIAN, UBUNTU), ("core", "agent")):
            expected = PAYLOAD["lean_hash"](distro, profile)
            script = f"$expectedUpgradeHash = '{expected}'".encode()
            data = PAYLOAD["bound"](script, distro, profile)
            self.assertEqual(PAYLOAD["sha"](data), expected)
            seen.add(expected)
            with self.assertRaises(ValueError):
                PAYLOAD["bound"](script * 2, distro, profile)
            with self.assertRaises(ValueError):
                PAYLOAD["bound"](script, distro, "agent" if profile == "core" else "core")
            # 即使脚本与附件同时被替换，也不能据此从现场学习可信值。
            with patch.dict(PAYLOAD["bound"].__globals__, build=lambda *_: b"other"), self.assertRaises(ValueError):
                PAYLOAD["bound"](f"$expectedUpgradeHash = '{PAYLOAD['sha'](b'other')}'".encode(), distro, profile)
        self.assertEqual(len(seen), 4)
        with self.assertRaises(ValueError):
            PAYLOAD["build"](DEBIAN, "other")

    def fixture(self, distro=DEBIAN, profile="core"):
        u, files, checks = unpack(PAYLOAD["build"](distro, profile))
        slug = PAYLOAD["target"](distro)["slug"]
        self.assertEqual(set(files), {
            f"usr/local/share/{slug}/instance.just", f"usr/local/lib/{slug}/proxy.py",
            *(f"usr/local/bin/{slug}-{name}" for name in ("terminal", "help", "setup")),
        })
        self.assertEqual(checks, {})
        self.enterContext(patch.object(transaction, "upgrade", u))
        case = transaction.UpgradeTests()
        self.addCleanup(case.doCleanups)
        with patch.object(transaction, "SOURCE", u.RECIPE[1:]):
            case.setUp()
        (case.root / u.SOURCE / ".git").rmdir()
        case.files, case.checks = files, checks
        case.put(u.IMAGE, f"{slug}-v1-{profile}\n".encode())
        case.put("usr/lib/os-release", f'ID={u.OS_ID}\nVERSION_ID="{u.OS_VERSION}"\n'.encode())
        case.put(transaction.USER, b"personal")
        (case.root / u.CONFIGURED).unlink()
        self.assertFalse((case.root / "home/agent/.local/share/chezmoi").exists())
        for path, (_, _, mode, uid) in files.items():
            self.assertEqual(uid, 0)
            case.put(path, b"old", mode)
        (case.root / u.RECIPE[1:]).unlink()
        self.enterContext(patch.object(u, "just", side_effect=lambda *args: {
            ("--version",): b"just 1.40.0\n",
            ("--no-dotenv", "--justfile", u.RECIPE, "--list"): b"setup",
            ("--no-dotenv", "--justfile", u.RECIPE): b"just -g list",
        }[args]))
        return case, u

    def test_exchange_and_protocol(self):
        for distro, profile in product((DEBIAN, UBUNTU), ("core", "agent")):
            with self.subTest(distro=distro, profile=profile):
                case, u = self.fixture(distro, profile)
                status = case.call("probe")
                self.assertRegex(status, r"^PLAN:[0-9a-f]{64}:5:[0-9a-f]{40}:[0-9a-f]{40}:0:0:0$")
                _, token, _, old, new, *_ = status.split(":")
                self.assertNotEqual(old, new)
                case.chown.assert_not_called()
                self.assertEqual(case.call("apply", token), "UPDATED")
                self.assertEqual(case.call("probe"), f"CURRENT:{new}:{new}:0:0:0")
                self.assertEqual(case.call("apply", token, code=2), "CHANGED")
                self.assertEqual((case.root / transaction.USER).read_bytes(), b"personal")
                for path, (_, content, _, _) in case.files.items():
                    self.assertEqual((case.root / path).read_bytes(), content)
                self.assertFalse(list((case.root / "etc").glob(u.STAGE_PREFIX + "*")))

    def test_identity_and_confirm(self):
        case, u = self.fixture()
        token = case.call("probe").split(":")[1]
        for suffix in ("", "-agent"):
            case.put(u.IMAGE, f"{u.PROJECT_SLUG}-v1{suffix}\n".encode())
            self.assertEqual(case.call("probe", code=2), "UNSUPPORTED")
            self.assertEqual(case.call("apply", token, code=2), "UNSUPPORTED")
        case.put(u.IMAGE, b"debian13-agent-v1-core\n")
        case.put("usr/lib/os-release", b"ID=ubuntu\nVERSION_ID=24.04\n")
        self.assertEqual(case.call("probe", code=2), "UNSUPPORTED")
        case.put("usr/lib/os-release", b"ID=debian\nVERSION_ID=13\n")
        token = case.call("probe").split(":")[1]
        case.put(transaction.HELPER, b"edited", 0o755)
        self.assertEqual(case.call("apply", token, code=2), "CHANGED")
        (case.root / u.READY).unlink()
        self.assertEqual(case.call("probe", code=2), "UNSUPPORTED")
        case.chown.assert_not_called()

    def test_rollback_and_unsafe_target(self):
        case, u = self.fixture()
        token = case.call("probe").split(":")[1]
        with patch.object(u, "navigation", side_effect=RuntimeError):
            self.assertEqual(case.call("apply", token, code=1), "FAILED")
        self.assertFalse((case.root / u.RECIPE[1:]).exists())
        for path in case.files.keys() - {u.RECIPE[1:]}:
            self.assertEqual((case.root / path).read_bytes(), b"old")
        self.assertFalse(list((case.root / "etc").glob(u.STAGE_PREFIX + "*")))
        (case.root / u.RECIPE[1:]).symlink_to(case.root / transaction.USER)
        self.assertEqual(case.call("probe", code=2), "CONFLICT:" + u.RECIPE[1:])
