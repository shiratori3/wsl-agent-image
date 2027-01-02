"""用合成根目录和固定命令替身检查六种实例入口，不读取宿主用户配置。"""

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
JUST = shutil.which("just")
SECRET = "SENSITIVE_probe_8877"


class Diagnostics(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))
        self.env = {"HOME": str(self.root / "home/agent"), "PATH": f"{self.root}/trap:/usr/bin:/bin",
                    "HTTP_PROXY": f"https://user:{SECRET}@example.invalid", "LANG": "C.UTF-8"}
        self.put("usr/bin/systemctl", """#!/bin/sh
case "$*" in
  *docker.service|*opencode.service) echo inactive; exit 3 ;;
  *) echo active ;;
esac
""", True)
        for name in ("systemctl", "docker", "opencode", "magpie", "node", "paseo", "git", "python3"):
            self.put("trap/" + name, f"#!/bin/sh\ntouch {self.root}/executed\n", True)

    def put(self, path, content="", executable=False):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
        if executable:
            target.chmod(0o755)
        return target

    def install(self, distro, profile):
        team = runpy.run_path(str(PROJECT / "lib/team.py"), init_globals={"DISTRO": distro, "PROFILE": profile})
        slug = team["SLUG"]
        system = f"usr/local/share/{slug}/instance.just"
        items = team["payload"]()
        recipe = items[system][0]
        self.recipe_sha = hashlib.sha256(recipe).hexdigest()
        self.bundle_sha = None
        if profile == "full":
            command = f"usr/local/lib/{slug}/instance_commands.py"
            script = items[command][0]
            for path in (f"usr/local/lib/{slug}/managed.py", team["BUNDLE"]):
                self.put(path, items[path][0])
            self.bundle_sha = hashlib.sha256(items[team["BUNDLE"]][0]).hexdigest()
            self.put(f"home/agent/.local/state/{slug}/configured")
            self.put("home/agent/.local/share/chezmoi/dot_config/just/justfile", recipe)
            self.put(f"home/agent/.config/{slug}/proxy.json", '{"mode":"windows","port":7890}')
            self.put("home/agent/.local/bin/magpie", SECRET, True)
            pnpm = self.root / "home/agent/.local/share/pnpm"
            modules = f"{slug}-apps/paseo/node_modules"
            self.paseo = self.put(pnpm / modules / "@getpaseo/cli/bin/paseo", SECRET, True)
            self.put(pnpm / modules / "@getpaseo/cli/package.json", "{}")
            self.links = {pnpm / "bin/paseo": f"../{modules}/.bin/paseo",
                          pnpm / modules / ".bin/paseo": "../@getpaseo/cli/bin/paseo"}
            for link, target in self.links.items():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.unlink(missing_ok=True)
                link.symlink_to(target)
            templates = team["templates"]()
            for path in (".config/magpie/plugins.json", ".paseo/config.json"):
                self.put("home/agent/" + path, templates[path])
            references = json.loads((PROJECT / "assets/apps/magpie-plugins.lock.json").read_text())["packages"]
            for name, spec in references.items():
                base = "home/agent/.local/share/magpie/community-plugins/" + name
                self.put(base + "/package.json", json.dumps(spec))
                for entry in spec["files"]:
                    self.put(base + "/" + entry, SECRET)
            base = "home/agent/.local/share/paseo-plugins/better-paseo/"
            self.put(base + "package.json", '{"version":"1.12.0"}')
            for entry in ("paseo-plugin.json", "index.client.ts", "index.server.ts"):
                self.put(base + entry, SECRET)
        else:
            command = f"usr/local/bin/{slug}-help"
            script = items[command][0]
            self.assertNotRegex(script.lower(), rb"paseo|magpie|mihomo|clash|official\.bundle")
            if profile == "core":
                self.assertNotRegex(script.lower(), rb"opencode|codex|\brtk\b")
            self.put(f"home/agent/.local/state/{slug}/windows-port", "7890\n")
        self.entry = self.put(command, script.decode().replace('ROOT = Path("/")', f"ROOT = Path({str(self.root)!r})")
                              .replace('"/usr/bin/systemctl"', repr(str(self.root / "usr/bin/systemctl"))), True)
        self.put(system, recipe)
        self.put("home/agent/.config/just/justfile", recipe.replace(f"/{command}".encode(), bytes(self.entry)))
        self.put("usr/lib/os-release", 'ID={}\nVERSION_ID="{}"\n'.format(*distro.split("-")))
        self.put("usr/bin/just", "fixture")
        self.put("usr/bin/docker", "fixture")
        self.put("etc/resolv.conf", "nameserver 127.0.0.13\n")
        os_id = distro.split("-")[0]
        suite = "trixie" if os_id == "debian" else "noble"
        self.put(f"etc/apt/sources.list.d/{os_id}.sources", (PROJECT / f"assets/base/{os_id}.sources").read_bytes())
        self.put("etc/apt/sources.list.d/docker.sources",
                 f"Types: deb\nURIs: https://download.docker.com/linux/{os_id}\nSuites: {suite}\n"
                 "Components: stable\nArchitectures: amd64\n"
                 "Signed-By: /etc/apt/keyrings/docker.asc 9DC858229FC7DD38854AE2D88D81803C0EBFCD88\n")
        for path in (".npmrc", ".bunfig.toml", ".config/pip/pip.conf", ".config/uv/uv.toml"):
            self.put("home/agent/" + path, items["home/agent/" + path][0])
        self.put("proc/sys/kernel/osrelease", "microsoft-standard-WSL2")
        self.put("run/systemd/system/fixture")
        self.put(f"etc/{slug}-initialized")
        self.put(f"etc/{slug}-image", slug + "-v1" + ("" if profile == "full" else "-" + profile) + "\n")
        if profile != "core":
            self.put("home/agent/.local/bin/opencode", SECRET, True)
        self.put("proc/net/tcp", "header\n" + "".join(
            f"0: {address}:{port:04X} remote 0A\n" for address, port in
            [("0D00007F", 53), ("0100007F", 6768), ("0100007F", 3431), ("0100007F", 3426)]))

    def call(self, *args, via_just=False, code=0):
        cmd = [JUST, "-g"] if via_just else ["/usr/bin/python3", "-I", "-B", self.entry]
        result = subprocess.run([*cmd, *args], cwd=self.root, env=self.env, capture_output=True, timeout=8, text=True)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertFalse((self.root / "executed").exists())
        return result.stdout

    def test_six_targets(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            for profile in ("core", "agent", "full"):
                with self.subTest(distro=distro, profile=profile):
                    self.install(distro, profile)
                    data = json.loads(self.call("doctor", "--json", via_just=bool(JUST)))
                    self.assertEqual((data["schema_version"], data["distro"], data["profile"]), (1, distro, profile))
                    self.assertEqual(data["health"], "ok", data["suggestions"])
                    self.assertEqual(data["upgrade"]["system_recipe_sha256"], self.recipe_sha)
                    self.assertEqual(data["upgrade"].get("official_bundle_sha256"), self.bundle_sha)
                    self.assertTrue(all(data["source_defaults"].values()))
                    self.assertTrue(data["system"]["wsl"])
                    self.assertTrue(data["proxy"]["environment"])
                    self.assertEqual(data["proxy"]["mode"], "windows")
                    self.assertEqual(len(data["plugins"]), 5 if profile == "full" else 0)
                    self.assertEqual("OpenCode" in data["applications"], profile != "core")
                    self.assertIn("node", data["reference_versions"])
                    self.assertTrue(all(not x["enabled"] and x["version_matches"] for x in data["plugins"].values()))
                    for cmd in ("doctor", "version", "status", "network", "plugins", "upgrade-check"):
                        text = self.call(cmd, via_just=bool(JUST))
                        self.assertIn(distro, text)
                        if cmd == "upgrade-check":
                            self.assertIn(self.recipe_sha, text)
                            if self.bundle_sha:
                                self.assertIn(self.bundle_sha, text)
                        if cmd == "network":
                            self.assertIn("just -g proxy setup" if profile == "full" else "just -g setup windows", text)
                        if cmd == "version" and profile == "full":
                            self.assertIn("1.12.0", text)
                    if profile != "full":
                        self.assertIn("未预装应用用户服务", self.call("services", via_just=bool(JUST)))
                    self.call("doctor", "--json", SECRET, code=2)

    def test_custom_sources_and_private_recipe(self):
        self.install("debian-13", "full")
        self.put("home/agent/.config/just/justfile", SECRET)
        self.put("home/agent/.npmrc", f"registry=https://registry.npmmirror.com.{SECRET}/")
        self.put("home/agent/.config/uv/uv.toml", f'url = "https://{SECRET}@example.invalid"')
        docker = self.root / "etc/apt/sources.list.d/docker.sources"
        docker.write_text(docker.read_text().replace("download.docker.com", "mirrors.aliyun.com/docker-ce"))
        data = json.loads(self.call("doctor", "--json"))
        self.assertEqual(data["health"], "warning")
        self.assertEqual(data["source_defaults"]["docker"], "阿里云")
        self.assertIsNone(data["source_defaults"]["npm"])
        self.assertIsNone(data["source_defaults"]["uv"])
        self.assertFalse(data["upgrade"]["personal_matches_system"])
        private_sha = hashlib.sha256(SECRET.encode()).hexdigest()
        self.assertNotIn(private_sha, json.dumps(data))
        self.assertNotIn(private_sha, self.call("upgrade-check"))
        text = self.call("network")
        self.assertNotIn("https://", text)
        self.assertIn("建议：", text)
        self.assertIn("npm、uv", text)

    def test_application_entries_and_markers(self):
        self.install("debian-13", "full")
        for link, target in self.links.items():
            link.unlink()
            link.symlink_to(self.paseo)
            data = json.loads(self.call("doctor", "--json"))
            self.assertFalse(data["applications"]["Paseo"]["installed"])
            self.assertEqual(data["health"], "warning")
            link.unlink()
            link.symlink_to(target)
        self.paseo.chmod(0o644)
        for name in ("magpie", "opencode"):
            (self.root / "home/agent/.local/bin" / name).chmod(0o644)
        self.put("etc/debian13-agent-initialized", SECRET)
        self.put("home/agent/.local/state/debian13-agent/configured", SECRET)
        data = json.loads(self.call("doctor", "--json"))
        self.assertFalse(any(app["installed"] for app in data["applications"].values()))
        self.assertFalse(data["upgrade"]["checks"]["initialized"])
        self.assertFalse(data["upgrade"]["checks"]["configured"])
        self.install("ubuntu-24.04", "agent")
        (self.root / "home/agent/.local/bin/opencode").chmod(0o644)
        data = json.loads(self.call("doctor", "--json"))
        self.assertFalse(data["applications"]["OpenCode"]["installed"])
        self.assertEqual(data["health"], "warning")

    def test_damaged_validator(self):
        self.install("debian-13", "full")
        managed = self.entry.with_name("managed.py")
        for source in (None, "", "x = 1", f"print('{SECRET}')\nraise SystemExit(1)",
                       "PASEO = '.paseo/config.json'\nMAGPIE_PLUGINS = '.config/magpie/plugins.json'\n"
                       f"def _plugin_config(*args):\n    print('{SECRET}')\n    raise RuntimeError('{SECRET}')"):
            with self.subTest(source=source):
                if source is None:
                    managed.unlink()
                else:
                    managed.write_text(source)
                data = json.loads(self.call("doctor", "--json"))
                self.assertEqual(data["health"], "warning")
                self.assertTrue(all(plugin["enabled"] is None for plugin in data["plugins"].values()))
                self.assertTrue(any("just -g plugins" in tip for tip in data["suggestions"]))
                self.assertIn("警告", self.call("plugins"))

    def test_unknowns_and_secrets(self):
        self.install("debian-13", "full")
        self.put("usr/bin/systemctl", f"#!/bin/sh\necho {SECRET}\n", True)
        self.put("home/agent/.config/debian13-agent/proxy.json", json.dumps({"mode": SECRET}))
        self.put("home/agent/.config/magpie/plugins.json", "[" * 2000)
        self.put("home/agent/.local/share/magpie/community-plugins/qoder/package.json", json.dumps({"version": SECRET}))
        config = self.root / "home/agent/.paseo/config.json"
        obj = json.loads(config.read_bytes())
        obj["daemon"]["auth"] = {"token": SECRET}
        obj["plugins"]["better-paseo"]["enabled"] = True
        config.write_text(json.dumps(obj))
        self.put("etc/debian13-agent-image", SECRET)
        self.put("proc/net/tcp", "header\nbad\n")
        data = json.loads(self.call("doctor", "--json"))
        self.assertTrue(data["plugins"]["better-paseo"]["enabled"])
        self.assertIsNone(data["plugins"]["qoder"]["enabled"])
        self.assertFalse(data["plugins"]["qoder"]["version_matches"])
        self.assertEqual(data["health"], "warning")
        self.assertEqual(data["docker"]["service"], "unknown")
        self.assertIsNone(data["ports"]["53"])
        self.assertFalse(data["upgrade"]["checks"]["image_marker"])
        self.call("doctor")

    def test_no_follow_or_block_and_timeout(self):
        self.install("ubuntu-24.04", "agent")
        path = self.root / "home/agent/.local/state/ubuntu2404-agent/windows-port"
        path.unlink()
        os.mkfifo(path)
        personal = self.put("home/agent/.config/just/justfile", SECRET)
        before = personal.stat()
        self.assertIn("/usr/local/share/ubuntu2404-agent/instance.just", self.call("upgrade-check"))
        self.assertEqual(before.st_mtime_ns, personal.stat().st_mtime_ns)
        path.unlink()
        path.symlink_to(self.put("outside", "7890"))
        data = json.loads(self.call("doctor", "--json"))
        self.assertEqual(data["proxy"]["mode"], "unknown")
        with patch("sys.argv", [str(self.entry)]), patch("builtins.print"):
            command = runpy.run_path(str(self.entry))
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("service", 2)):
            self.assertEqual(command["unit_state"]("docker.service"), "unknown")
