"""只在已核验种子输入时兼容旧 Core 的整套模板。"""

import hashlib
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
# 89624f2 中两份 just 副本及帮助程序的原始摘要；其余 21 项未变。
OLD = {
    "debian-13": ("abf73af35d37a40ccd24cb25f566305f602db1f8eb408b5a90a3f543321eb9a7",
                  "493c3eecafc5a3c532240a6495acc41e633e3e547d217a42fd9f61f5978e12bc"),
    "ubuntu-24.04": ("f3c2786b37f4772f38bf4bd88a23d20b7f784f36874259f426d283b17c8a7420",
                     "b137de307b4779dc71bff874f172ccef0a9fb79ba3a9831c364962e9c1685db1"),
}


class SeedTemplates(unittest.TestCase):
    def test_whole_contract_only(self):
        for distro, (just, help_sha) in OLD.items():
            with self.subTest(distro=distro):
                image = runpy.run_path(str(ROOT / "image.py"), init_globals=dict(DISTRO=distro, PROFILE="core"))
                check = image["check_templates"]
                slug = image["SLUG"]
                current, members = {}, {}
                for name, (data, mode, owner) in image["TEAM_FILES"].items():
                    current[name] = hashlib.sha256(data).digest()
                    members[name] = SimpleNamespace(mode=mode, uid=owner, gid=owner)
                self.assertEqual(len(current), 24)
                user = "home/agent/.config/just/justfile"
                system = f"usr/local/share/{slug}/instance.just"
                helper = f"usr/local/bin/{slug}-help"
                old = current | {user: bytes.fromhex(just), system: bytes.fromhex(just),
                                 helper: bytes.fromhex(help_sha)}
                check(current, members, seed_input=False)
                check(current, members, seed_input=True)
                check(old, members, seed_input=True)
                with self.assertRaisesRegex(ValueError, "出厂模板"):
                    check(old, members, seed_input=False)
                for name in (user, system, helper):
                    for a, b in ((current, old), (old, current)):
                        with self.assertRaisesRegex(ValueError, "出厂模板"):
                            check(a | {name: b[name]}, members, seed_input=True)
                for field in ("mode", "uid", "gid"):
                    with patch.object(members[user], field, 1), self.assertRaisesRegex(ValueError, "出厂模板"):
                        check(old, members, seed_input=True)
                for invalid in (old | {"home/agent/.zshrc": bytes(32)}, {k: v for k, v in old.items() if k != user}):
                    with self.assertRaisesRegex(ValueError, "出厂模板"):
                        check(invalid, members, seed_input=True)

    def test_only_locked_core(self):
        for profile in ("core", "agent"):
            image = runpy.run_path(str(ROOT / "image.py"), init_globals=dict(PROFILE=profile))
            with self.assertRaisesRegex(ValueError, "锁定 Core"):
                image["verify_image"](None, locked=profile != "core", seed_input=True)

    def test_public_digest_checked_before_compatibility(self):
        for module in ("public_projection.py", "noble_public_projection.py"):
            verify = runpy.run_path(str(ROOT / "lib" / module))["verify"]
            image = Mock()
            with (patch.dict(verify.__globals__, image_module=image),
                  patch.dict(verify.__globals__["BUILD"], file_sha=lambda _: "1" * 64),
                  self.assertRaisesRegex(ValueError, "归档摘要")):
                verify(Path(__file__), "0" * 64, seed_input=True)
            image.assert_not_called()
