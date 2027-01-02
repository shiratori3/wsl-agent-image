"""在离线替身中验证交付附件的目标绑定和跨发行版拒绝行为。"""

import ast
import os
from pathlib import Path
import runpy
from types import ModuleType
import unittest
from unittest.mock import patch

import test_upgrade_commands as transaction


PROJECT = Path(__file__).resolve().parents[1]
PAYLOAD = runpy.run_path(str(PROJECT / "lib/upgrade_payload.py"))
UBUNTU = "ubuntu-24.04"
DEBIAN = "debian-13"


def unpack(data):
    program = ast.parse(data)
    entry = program.body.pop().value
    module = ModuleType("isolated_upgrade")
    exec(compile(program, "upgrade-commands.py", "exec"), vars(module))
    return module, *map(ast.literal_eval, entry.args)


class UpgradeTargets(unittest.TestCase):
    def test_binding_and_scope(self):
        debian = PAYLOAD["build"]()
        self.assertEqual(debian, PAYLOAD["build"](DEBIAN))
        with self.assertRaises(ValueError):
            PAYLOAD["build"]("ubuntu-22.04")
        ubuntu = PAYLOAD["build"](UBUNTU)
        script = f"$expectedUpgradeHash = '{PAYLOAD['sha'](ubuntu)}'".encode()
        self.assertEqual(PAYLOAD["bound"](script, UBUNTU), ubuntu)
        with self.assertRaises(ValueError):
            PAYLOAD["bound"](script)
        u, files, checks, (versions, bundle, legacy) = unpack(ubuntu)
        self.assertEqual((len(versions), len(versions[0][1]), legacy), (3, 18, ()))
        self.assertEqual(versions[0][0], "447b6e0a8f3fb8fe11a147e63a37c9bc82cf2aed")
        self.assertEqual(u.official_verify(bundle, versions), (versions[-1][0], None))
        self.assertEqual(u.official_verify(u.official_build(versions[:1]), versions), (versions[0][0], None))
        for history in (versions, PAYLOAD["release"]()[0]):
            old, current, latest = (tree for _, tree in history[-3:])
            recipe = "dot_config/just/justfile"
            self.assertEqual({k for k in latest if current[k] != latest[k]}, {recipe})
            self.assertIn(b"doctor", latest[recipe])
            login = "dot_config/zsh/85.login.sh"
            self.assertEqual({k for k in current if old[k] != current[k]}, {login})
            self.assertNotIn(b"--first", current[login])
            for service in (b"paseo", b"magpie"):
                self.assertIn(b"just -g passwd " + service + b" show", current[login])
        self.assertEqual(len(files), 49)
        self.assertIn("home/agent/.config/systemd/user/ubuntu2404-agent-opencode.service", files)
        self.assertIn("etc/systemd/user-generators/60-ubuntu2404-agent-memory", files)
        self.assertIn("usr/local/lib/ubuntu2404-agent/optional.py", checks)
        self.assertNotIn("debian13-agent", repr((files, checks, versions)))
        self.assertEqual(u.OFFICIAL_BUNDLE, "usr/local/share/ubuntu2404-agent/official.bundle")
        self.assertEqual(u._DEFAULTS, "usr/local/lib/ubuntu2404-agent/defaults.json")
        self.assertEqual(u.PENDING, ".ubuntu2404-upgrade-pending.json")
        self.assertTrue(u.lock_bytes((None, b"pending")).startswith(b"ubuntu2404-agent-upgrade-v1:"))

    def check_instance(self, distro, slug, release, other):
        foreign = DEBIAN if distro == UBUNTU else UBUNTU
        self.enterContext(patch.dict(os.environ, DISTRO=foreign, AGENT_DISTRO=foreign))
        u, *_ = unpack(PAYLOAD["build"](distro))
        self.assertEqual(u.IMAGE, f"etc/{slug}-image")
        self.enterContext(patch.object(transaction, "upgrade", u))
        fixture = transaction.UpgradeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.put(u.IMAGE, f"{slug}-v1\n".encode())
        fixture.put("usr/lib/os-release", release)
        self.assertTrue(u.run(fixture.files, fixture.checks, ["probe"]).startswith("PLAN:"))
        invalid = [other, release + b"ID=other\n", release.replace(b"ID=", b"ID=other", 1)]
        if distro == UBUNTU:
            invalid.extend((release.replace(b"24.04", b"22.04"), release.replace(b"24.04", b"24x04")))
        else:
            invalid.append(release.replace(b"13", b"12"))
        for data in invalid:
            fixture.put("usr/lib/os-release", data)
            with self.subTest(data=data), self.assertRaisesRegex(u.Refused, "UNSUPPORTED"):
                u.instance()
        fixture.put("usr/lib/os-release", release)
        fixture.put(u.IMAGE, b"wrong-agent-v1\n")
        with self.assertRaisesRegex(u.Refused, "UNSUPPORTED"):
            u.instance()

    def test_ubuntu_instance(self):
        self.check_instance(UBUNTU, "ubuntu2404-agent", b'ID=ubuntu\nVERSION_ID="24.04"\n',
                            b'ID=debian\nVERSION_ID="13"\n')

    def baseline(self, distro):
        u, files, checks, release = unpack(PAYLOAD["build"](distro))
        self.enterContext(patch.object(transaction, "upgrade", u))
        fixture = transaction.UpgradeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        if distro == UBUNTU:
            fixture.put(u.IMAGE, b"ubuntu2404-agent-v1\n")
            fixture.put("usr/lib/os-release", b'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n')
        (fixture.root / u.SOURCE / ".git").rmdir()
        team = runpy.run_path(str(PROJECT / "lib/team.py"), init_globals={"DISTRO": distro})
        for name, (data, mode, _) in team["payload"]().items():
            fixture.put(name, data, mode)
        for name, interfaces in checks.items():
            if not interfaces:
                fixture.put(name, b"runtime", 0o755)
        return fixture, u, files, checks, release

    def test_ubuntu_upgrade_from_clean_baseline(self):
        fixture, u, files, checks, release = self.baseline(UBUNTU)
        fixture.put(u.OFFICIAL_BUNDLE, PAYLOAD["release"]()[1])
        with self.assertRaisesRegex(u.Refused, "BASELINE"):
            u.run(files, checks, ["probe"], release)
        fixture.put(u.OFFICIAL_BUNDLE, release[1])
        plan = u.run(files, checks, ["probe"], release)
        self.assertTrue(plan.endswith(":INIT"), plan)
        self.assertEqual(u.run(files, checks, ["apply", plan.split(":")[1]], release), "UPDATED")
        self.assertTrue(u.run(files, checks, ["probe"], release).startswith("CURRENT:"))
        self.assertTrue((fixture.root / u.SOURCE / ".git/refs/heads/stable").is_file())
        self.assertEqual((fixture.root / transaction.HELPER).read_bytes(), b"helper")

    def check_login_upgrade(self, distro):
        fixture, u, files, checks, release = self.baseline(distro)
        versions = release[0]
        fixture.put(u.OFFICIAL_BUNDLE, u.official_build(versions[:-2]))
        key = "dot_config/zsh/85.login.sh"
        old, new = (tree[key] for _, tree in versions[-3::2])
        paths = [(u.SOURCE + "/" + key, b"# source\n"), (u.HOME + "/.config/zsh/85.login.sh", b"# active\n")]
        for path, local in paths:
            fixture.put(path, old + local)
        config = fixture.put(u.HOME + "/.paseo/config.json", b"private", 0o600)
        plan = u.run(files, checks, ["probe"], release)
        self.assertIn(f":{versions[-3][0]}:{versions[-1][0]}:", plan)
        self.assertEqual(u.run(files, checks, ["apply", plan.split(":")[1]], release), "UPDATED")
        for path, local in paths:
            self.assertEqual((fixture.root / path).read_bytes(), new + local)
        self.assertEqual(config.read_bytes(), b"private")
        self.assertTrue(u.run(files, checks, ["probe"], release).startswith("CURRENT:"))

    def test_debian_login_upgrade(self):
        self.check_login_upgrade(DEBIAN)

    def test_ubuntu_login_upgrade(self):
        self.check_login_upgrade(UBUNTU)

    def test_previous_recipe_upgrade(self):
        for distro in (DEBIAN, UBUNTU):
            with self.subTest(distro=distro):
                fixture, u, files, checks, release = self.baseline(distro)
                versions = release[0]
                fixture.put(u.OFFICIAL_BUNDLE, u.official_build(versions[:-1]))
                previous, current = (tree["dot_config/just/justfile"] for _, tree in versions[-2:])
                self.assertNotIn(b"doctor", previous)
                for path in (transaction.SOURCE, transaction.USER):
                    fixture.put(path, previous)
                plan = u.run(files, checks, ["probe"], release)
                self.assertIn(f":{versions[-2][0]}:{versions[-1][0]}:", plan)
                self.assertEqual(u.run(files, checks, ["apply", plan.split(":")[1]], release), "UPDATED")
                for path in (transaction.SOURCE, transaction.USER):
                    self.assertEqual((fixture.root / path).read_bytes(), current)
                self.assertTrue(u.run(files, checks, ["probe"], release).startswith("CURRENT:"))

    def test_debian_instance(self):
        self.check_instance(DEBIAN, "debian13-agent", b'ID=debian\nVERSION_ID="13"\n',
                            b'ID=ubuntu\nVERSION_ID="24.04"\n')
