"""仅检查完整母版的默认组合；清单不是构建输入，集成关系不表示单向强依赖或启动顺序。"""

import json
from pathlib import Path
import runpy
import shlex
import subprocess
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
MANIFEST = PROJECT / "tests/default-components.json"


def base(distro, script, *args):
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", "source lib/base.sh\n" + script, "test", *args],
        cwd=PROJECT, env={"AGENT_DISTRO": distro, "PATH": "/usr/bin:/bin"},
        text=True, capture_output=True,
    )


class DefaultComponents(unittest.TestCase):
    def setUp(self):
        self.defaults = json.loads(MANIFEST.read_bytes())

    def check_apps(self, image):
        app = image["PROVISION"]
        roles = set(app["FILES"].values())
        self.assertEqual(image["PLAN"]["roles"], roles)
        self.assertIn("npm-apps", roles)
        installed = (roles - {"npm-apps", "licenses"}) | {"chezmoi", "paseo", "dsh"}
        self.assertCountEqual(self.defaults["preinstalled"], installed)
        executables = {Path(path).name for path in image["EXECUTABLES"]}
        for name in ("chezmoi", "opencode", "magpie", "dsh", "docker"):
            self.assertIn(name, executables)

        npm = {}
        for name, package in (("paseo", "@getpaseo/cli"), ("dsh", "@deepseek-ai/dsh")):
            lock = PROJECT / "lib/app-locks" / name / "package-lock.json"
            npm[name] = json.loads(lock.read_bytes())["packages"]
            self.assertEqual(npm[name]["node_modules/" + package]["version"], app[name.upper()])
        server = npm["paseo"]["node_modules/@getpaseo/server"]
        self.assertEqual(server["dependencies"]["@opencode/client"], app["OPENCODE_CLIENT"])
        client = f".local/share/pnpm/{image['SLUG']}-apps/paseo/node_modules/@opencode/client"
        self.assertIn(image["AGENT"] + client + "/dist/promise/service.js", image["REQUIRED_FILES"])
        self.assertCountEqual(self.defaults["enabled_user_units"], image["USER_UNITS"])

        def payload(path):
            return image["TEAM_FILES"][image["AGENT"] + path][0]

        paseo = json.loads(payload(".paseo/config.json"))
        providers = paseo["agents"]["providers"]
        self.assertEqual(providers["dsh"]["command"], ["dsh", "--profile", "acp"])
        unit = payload(".config/systemd/user/paseo.service").decode()
        self.assertIn(f"/usr/local/bin/{image['SLUG']}-opencode ready", unit)
        magpie = json.loads(payload(".config/magpie/settings.json"))
        hub = json.loads(payload(".config/opencode/opencode.json"))["mcp"]["magpie"]
        self.assertIs(hub["enabled"], True)
        self.assertEqual(hub["url"], f"http://127.0.0.1:{magpie['port']}/mcp/magpie/hub/opencode")
        self.assertTrue(image["SKILL_LINKS"])
        for path, target in image["SKILL_LINKS"].items():
            self.assertEqual(path, image["AGENT"] + ".config/opencode/skills/" + Path(target).name)
            self.assertTrue(target.startswith("/" + image["AGENT"] + ".config/magpie/library/skills/"))
        plugin = app["BETTER_PASEO_ID"]
        self.assertIs(paseo["pluginsEnabled"], True)
        self.assertEqual(paseo["plugins"][plugin]["path"], "/" + image["BETTER_PASEO_DIR"])
        enabled = [key for key, value in paseo["plugins"].items() if value["enabled"] is True]
        self.assertIs(paseo["plugins"][plugin]["enabled"], False)
        entries = json.loads(payload(".config/magpie/plugins.json"))["plugins"]
        self.assertEqual(len(entries), 4)
        for entry in entries:
            self.assertIs(entry["off"], True)
            self.assertEqual(entry["autoUpdate"], "off")
        self.assertCountEqual(self.defaults["enabled_paseo_plugins"], enabled)

        links = self.defaults["integrations"]
        expected = {"paseo": {"opencode", "dsh"}, "opencode": {"magpie"}, plugin: {"paseo"}}
        self.assertEqual(links.keys(), expected.keys())
        for source, targets in links.items():
            self.assertTrue({source, *targets} <= installed, source)
            self.assertCountEqual(targets, expected[source])

    def check_optional(self, image):
        lock = json.loads((PROJECT / "components.lock.json").read_bytes())["packages"]
        self.assertEqual(image["PLAN"]["packages"], lock.keys())
        offline = self.defaults["offline_only"]
        self.assertEqual(offline.keys(), lock.keys() - {"chezmoi"})
        self.assertFalse(offline.keys() & set(self.defaults["preinstalled"]))
        self.assertFalse(offline.keys() & {Path(path).name for path in image["EXECUTABLES"]})
        for name, leaf in offline.items():
            field = "download_sha256" if name == "agy" else "sha256"
            self.assertEqual(image["OPTIONAL_FILES"][image["TEAM"]["OPTIONAL"] + leaf], lock[name][field])
            # 面板位于产品数据目录下，归档验收禁止整个目录出现。
            target = f".local/share/{image['SLUG']}" if name == "zashboard" else ".local/bin/" + name
            self.assertIn(image["AGENT"] + target, image["FORBIDDEN"])
        self.assertIn(image["UNIT_PATH"] + "default.target.wants/mihomo.service", image["FORBIDDEN"])
        self.assertNotIn("mihomo.service", image["USER_UNITS"])

    def check_docker(self, image):
        docker = self.defaults["docker"]
        distro = image["DISTRO"]
        packages = docker["preinstalled"]
        result = base(distro, 'printf "%s\\n" "${DOCKER_PACKAGES[@]}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(packages, result.stdout.splitlines())
        rows = [line.split() for line in image["TARGETS"]["system_lock"](distro)]
        locked = [row for row in rows if row[0] in packages]
        self.assertCountEqual([row[0] for row in locked], packages)
        for name, version, arch, mark, digest, url in locked:
            self.assertEqual((arch, mark), ("amd64", "manual"), name)
            self.assertIn(image["SPEC"]["codename"], version)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertTrue(url.startswith(f"https://download.docker.com/linux/{image['SPEC']['id']}/"), name)

        # 只读取 Bash 解析后的函数声明，不执行安装、联网或 systemctl。
        for func in ("install_docker_packages", "install_locked_system"):
            result = base(distro, 'declare -f "$1"', func)
            self.assertEqual(result.returncode, 0, result.stderr)
            commands = [shlex.split(line.rstrip(";")) for line in result.stdout.splitlines()
                        if line.lstrip().startswith("systemctl ")]
            self.assertEqual(len(commands), 1, func)
            self.assertEqual(commands[0][:3], ["systemctl", "--root=/", "disable"])
            self.assertCountEqual(commands[0][3:], docker["disabled_units"])

        # 对真实账号验收函数分别提供普通组和越权组，不查询宿主账号。
        self.assertIs(docker["agent_in_group"], False)
        for groups, code in (("agent", 0), ("agent docker", 1)):
            result = base(distro, """
                dpkg-query() { return 1; }
                groups_fixture=$1
                id() { echo "$groups_fixture"; }
                check_image_accounts
            """, groups)
            self.assertEqual(result.returncode, code, result.stderr)

    def test_complete_defaults(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            with self.subTest(distro=distro):
                image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": distro})
                self.check_apps(image)
                self.check_optional(image)
                self.check_docker(image)

    def test_reject_drift(self):
        image = runpy.run_path(str(PROJECT / "image.py"))
        defaults = self.defaults
        cases = (
            (defaults, "preinstalled", [n for n in defaults["preinstalled"] if n != "uv"], self.check_apps),
            (defaults["integrations"], "paseo", ["codex", "dsh"], self.check_apps),
            (image, "USER_UNITS", ("paseo.service",), self.check_apps),
            (defaults, "offline_only", {k: v for k, v in defaults["offline_only"].items() if k != "agy"},
             self.check_optional),
            (defaults["docker"], "disabled_units", ["docker.service", "containerd.service"], self.check_docker),
        )
        for source, key, value, check in cases:
            with self.subTest(key=key), patch.dict(source, {key: value}), self.assertRaises(AssertionError):
                check(image)


if __name__ == "__main__":
    unittest.main()
