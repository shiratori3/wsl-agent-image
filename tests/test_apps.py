import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
ASSETS = PROJECT / "assets/apps"


def load(name, file):
    loader = importlib.machinery.SourceFileLoader(name, str(ASSETS / file))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


app = load("provision", "provision.py")
bridge = load("bridge", "bridge.py")


def file(path, content=b"fixture\n", mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(mode)
    return path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive(source, target, mode="w:gz"):
    with tarfile.open(target, mode) as out:
        for path in sorted(source.iterdir()):
            out.add(path, arcname=path.name)


def better_paseo_fixture(directory):
    manifest = {"id": app.BETTER_PASEO_ID, "requirements": {"paseo": ">=0.20.0"}}
    file(directory / "paseo-plugin.json", json.dumps(manifest).encode())
    package = {"name": app.BETTER_PASEO_ID, "version": app.BETTER_PASEO_VERSION, "license": "MIT"}
    file(directory / "package.json", json.dumps(package).encode())
    for name in ("index.client.ts", "index.server.ts", "LICENSE", "THIRD-PARTY-NOTICES.txt",
                 "server/tasks-chunk.ts", "server/highlight-worker-source.ts", "server/highlight-dependencies.ts",
                 "server/locale-packs.ts"):
        file(directory / name)
    return manifest


def magpie_fixture(target, omit=None):
    upstream = target / f"plugins-{app.MAGPIE_PLUGINS_REV}"
    file(upstream / "LICENSE", b"MIT fixture\n")
    for slug, spec in app.MAGPIE_PLUGINS["packages"].items():
        directory = upstream / "packages" / slug
        pkg = {"name": spec["name"], "version": spec["version"], "license": "MIT", "main": "./opencode.mjs",
               "type": "module", "exports": {".": "./opencode2.mjs"},
               "files": [*spec["files"], *(n.split("/")[0] for n in spec["notices"])]}
        file(directory / "package.json", json.dumps(pkg).encode())
        for name in (*spec["files"], *spec["notices"]):
            if omit != (slug, name):
                file(directory / name)
        file(directory / "test.mjs")
    file(upstream / "packages/trae/LICENSES/unlisted.txt")
    file(upstream / "packages/other/index.mjs")


def git_bundle(root, dest, entries):
    root.mkdir()
    for path in entries:
        file(root / path)
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    for args in (("init", "-q", "--template="), ("add", "."), ("commit", "-qm", "fixture"),
                 ("bundle", "create", str(dest), "HEAD")):
        subprocess.run(("git", "-C", str(root), *args), env=env, check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], env=env, text=True).strip()


class Apps(unittest.TestCase):
    def setUp(self):
        temporary = PROJECT / ".tmp"
        temporary.mkdir(exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="debian13-agent-apps-test-", dir=temporary)))

    def test_target_selection(self):
        for env, expected in (({}, "debian-13"), ({"AGENT_DISTRO": "ubuntu-24.04"}, "ubuntu-24.04"),
                              ({"AGENT_DISTRO": ""}, "")):
            with patch.dict(os.environ, env, clear=True), patch.object(app, "check_target", side_effect=ValueError) as check, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(app.main(self.tmp), 1)
                check.assert_called_once_with(expected)

    def test_target_validation(self):
        self.enterContext(patch.object(app, "HOME", self.tmp))
        root = self.enterContext(patch.object(os, "geteuid", return_value=0))
        uname = self.enterContext(patch.object(os, "uname", return_value=SimpleNamespace(machine="x86_64")))
        arch = self.enterContext(patch.object(subprocess, "check_output", return_value="amd64\n"))
        account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir=str(self.tmp))
        self.enterContext(patch.object(app.pwd, "getpwnam", return_value=account))
        release = self.enterContext(patch.object(app.platform, "freedesktop_os_release"))
        for distro in ("", "ubuntu", "debian-12"):
            with self.assertRaisesRegex(ValueError, "未知发行版"):
                app.check_target(distro)
        release.assert_not_called()
        release.return_value = dict(ID="debian", VERSION_ID="13", VERSION_CODENAME="trixie")
        self.assertIs(app.check_target("debian-13"), account)
        target = "ubuntu-24.04"
        with self.assertRaises(ValueError):
            app.check_target(target)
        release.return_value = dict(ID="ubuntu", VERSION_ID="24.04", VERSION_CODENAME="noble")
        self.assertIs(app.check_target(target), account)
        arch.assert_called_with(["/usr/bin/dpkg", "--print-architecture"], text=True)
        for field in release.return_value:
            with patch.dict(release.return_value, {field: "other"}), self.assertRaises(ValueError):
                app.check_target(target)
        for obj, field, bad in ((root, "return_value", 1000), (uname.return_value, "machine", "aarch64"),
                                (arch, "return_value", "i386"), (account, "pw_uid", 0),
                                (account, "pw_gid", 0), (account, "pw_dir", "/root")):
            with patch.object(obj, field, bad), self.assertRaises(ValueError):
                app.check_target(target)

    def test_verified_bundle_to_image_without_starting_apps(self):
        root = self.tmp
        source = root / "inputs"
        source.mkdir()
        paths = {role: source / name for name, role in app.FILES.items()}
        # 各类归档使用真实 tar/zip/git 逻辑，应用程序本体全部是不会执行的 fixture。
        for name in ("mise", "magpie", "lightpanda"):
            file(paths[name])
        for name, version in (("node", app.NODE), ("node-dsh", app.NODE_DSH)):
            directory = root / name / f"node-v{version}-linux-x64"
            for leaf in ("bin/node", "bin/npm", "bin/npx", "LICENSE"):
                file(directory / leaf, mode=0o755)
            archive(directory.parent, paths[name], "w:xz")
        for role, members in (
                ("pnpm", ("bundle/pnpm", "bundle/pnpx")),
                ("gitstatusd", ("gitstatusd-linux-x86_64",)),
                ("rtk", ("rtk", "LICENSE", "LICENSE-ENGINE")), ("opencode", ("opencode",)),
                ("uv", ("uv-archive/uv", "uv-archive/uvx"))):
            for name in members:
                file(root / role / name, mode=0o755)
            archive(root / role, paths[role])
        with zipfile.ZipFile(paths["bun"], "w") as bundle:
            bundle.writestr("bun-linux-x64-baseline/bun", b"bun")
        commits = {
            "zinit": git_bundle(root / "zinit", paths["zinit"], ("zinit.zsh", "LICENSE")),
            "p10k": git_bundle(root / "p10k", paths["p10k"], ("powerlevel10k.zsh-theme", "gitstatus/build.info", "LICENSE")),
        }

        npm = root / "npm"
        for name, packages in (
                ("paseo", {"@getpaseo/cli": app.PASEO, "@getpaseo/server": app.PASEO, "@opencode/client": "2.0.10"}),
                ("dsh", {"@deepseek-ai/dsh": app.DSH})):
            file(npm / name / "package.json", b'{"private":true}')
            entries = {}
            for package, version in packages.items():
                path = f"node_modules/{package}"
                entries[path] = {"version": version, "integrity": app.NPM_INTEGRITY.get(package)}
                file(npm / name / path / "package.json", json.dumps({"name": package, "version": version}).encode())
            file(npm / name / "package-lock.json", json.dumps({"packages": entries}).encode())
        file(npm / "paseo/node_modules/@getpaseo/server/dist/server/web-ui/index.html")
        file(npm / "paseo/node_modules/@opencode/client/dist/promise/service.js")
        file(npm / "paseo/node_modules/node-pty/prebuilds/linux-x64/pty.node")
        for app_name, target in (("paseo", "@getpaseo/cli/bin/paseo"), ("dsh", "@deepseek-ai/dsh/lib/bin.js")):
            file(npm / app_name / "node_modules" / target, mode=0o755)
            link = npm / app_name / "node_modules/.bin" / app_name
            link.parent.mkdir()
            link.symlink_to(Path("..") / target)
        archive(npm, paths["npm-apps"])

        plugin = root / "better-paseo"
        better_paseo_fixture(plugin)
        archive(plugin, paths["better-paseo"])
        magpie_fixture(root / "community")
        archive(root / "community", paths["magpie-plugins"])
        model_digests = {}
        for name in app.MODEL_SHA256:
            model_digests[name] = sha(file(root / "models" / name, name.encode()))
        archive(root / "models", paths["models"])
        for name in app.LICENSE_ROLES:
            file(root / "licenses" / f"{name}.txt")
        file(root / "licenses/gitstatus-v1.5.4-source.tar.gz")
        lib_source = file(root / "licenses" / app.LIBGIT2_SOURCE)
        browser_source = file(root / "licenses" / app.LIGHTPANDA_SOURCE)
        archive(root / "licenses", paths["licenses"])
        manifest = source / "SHA256SUMS"
        manifest.write_text("".join(f"{sha(path)}  {path.name}\n" for path in paths.values()))

        snapshots = root / "snapshots"
        snapshots.mkdir()
        stage = root / "stage"
        stage.mkdir()
        home = root / "home"
        home.mkdir()
        with (
            patch.object(app, "COMMITS", commits),
            patch.object(app, "UPSTREAM_SHA256", {role: sha(paths[role]) for role in app.UPSTREAM_SHA256}),
            patch.object(app, "MODEL_SHA256", model_digests),
            patch.object(app, "LIBGIT2_SHA256", sha(lib_source)),
            patch.object(app, "LIGHTPANDA_SOURCE_SHA256", sha(browser_source)),
            patch.object(app, "LIGHTPANDA_LICENSE_SHA256", sha(root / "licenses/lightpanda.txt")),
            patch.multiple(app, HOME=home, MISE=home / ".local/share/mise", ZINIT=home / ".local/share/zinit",
                           MAGPIE=home / ".config/magpie", UNITS=home / ".config/systemd/user",
                           BETTER_PASEO_TREE=app.better_paseo_digest(plugin),
                           BETTER_PASEO_DIR=home / app.BETTER_PASEO_DIR.relative_to(app.HOME)),
        ):
            app.snapshot(source, snapshots)
            runtimes = app.prepare(snapshots, stage)
            collision = file(home / ".local/libexec/rtk/LICENSE")
            with self.assertRaisesRegex(ValueError, "已存在"):
                app.publish(snapshots, stage, runtimes, os.getuid(), os.getgid())
            self.assertFalse((home / ".paseo/config.json").exists())
            collision.unlink()
            app.publish(snapshots, stage, runtimes, os.getuid(), os.getgid())

        registry = "https://registry.npmmirror.com/"
        index = "https://pypi.tuna.tsinghua.edu.cn/simple"
        self.assertEqual((home / ".npmrc").read_text().strip(), f"registry={registry}")
        self.assertEqual(tomllib.loads((home / ".bunfig.toml").read_text()), {"install": {"registry": registry}})
        self.assertEqual(tomllib.loads((home / ".config/uv/uv.toml").read_text())["index"],
                         [{"name": "tuna", "url": index, "default": True}])
        self.assertEqual((home / ".config/pip/pip.conf").read_text().strip(), f"[global]\nindex-url = {index}")
        cfg = json.loads((home / ".paseo/config.json").read_text())
        self.assertEqual(cfg["daemon"], {"listen": "127.0.0.1:6768", "relay": {"enabled": False}})
        self.assertEqual(cfg["features"], {"webUi": {"enabled": True}, "dictation": {"enabled": False},
                                          "voiceMode": {"enabled": False}})
        self.assertEqual(cfg["agents"]["providers"]["dsh"]["command"], ["dsh", "--profile", "acp"])
        self.assertIs(cfg["pluginsEnabled"], True)
        self.assertEqual(cfg["plugins"], {"better-paseo": {
            "source": "directory", "path": str(app.BETTER_PASEO_DIR), "enabled": False,
        }})
        installed_plugin = home / app.BETTER_PASEO_DIR.relative_to(app.HOME)
        self.assertEqual(app.better_paseo_digest(installed_plugin), app.better_paseo_digest(plugin))
        self.assertEqual(list(installed_plugin.parent.iterdir()), [installed_plugin])
        settings = json.loads((home / ".config/magpie/settings.json").read_text())
        for name in ("agentTelemetryOff", "noStats", "noUsageStats", "noAutoUpdate", "noAutoDownload",
                     "redactModel", "redactPersonal"):
            self.assertIs(settings[name], True)
        self.assertIs(settings["otel"]["enabled"], False)
        self.assertEqual(settings["redactModelName"], "astrlink-guard")
        for name in ("paseo.service", "magpie-windows-web.service"):
            unit_dir = home / ".config/systemd/user"
            self.assertEqual((unit_dir / "default.target.wants" / name).resolve(), unit_dir / name)
        self.assertIn("Environment=MAGPIE_BUN=%h/.local/bin/bun\n",
                      (unit_dir / "magpie-windows-web.service").read_text())
        paths = [line for line in (unit_dir / "magpie-windows-web.service").read_text().splitlines()
                 if line.startswith("Environment=PATH=")]
        self.assertEqual(paths, [f"Environment=PATH=%h/.local/bin:%h/.local/share/mise/installs/node/{app.NODE}/bin:"
                                 "%h/.local/share/mise/shims:%h/.local/share/pnpm/bin:/usr/local/bin:/usr/bin:/bin"])
        self.assertEqual((home / ".local/share/mise/shims/node").resolve(strict=True), home / ".local/bin/mise")
        self.assertEqual(sha(home / ".local/bin/lightpanda"), sha(snapshots / "lightpanda"))
        self.assertTrue((home / ".local/share/pnpm/bin/paseo").resolve(strict=True).is_file())
        self.assertTrue((home / ".local/lib/dsh/node/bin/node").is_file())
        for name in ("LICENSE", "LICENSE-ENGINE"):
            self.assertEqual((home / ".local/libexec/rtk" / name).read_bytes(), (root / "rtk" / name).read_bytes())
        self.assertTrue((home / ".local/share/zinit/plugins" / app.P10K / "gitstatus/usrbin/gitstatusd").is_file())
        self.assertTrue((home / f".local/share/magpie/models/astrlink-guard/{app.MODEL_REV}/licenses/MiniLM-MIT.txt").is_file())
        installed = home / app.MAGPIE_PLUGINS["directory"]
        plugin_list = home / ".config/magpie/plugins.json"
        self.assertEqual(stat.S_IMODE(plugin_list.stat().st_mode), 0o600)
        self.assertEqual(set(p.name for p in installed.iterdir()), {"qoder", "trae", "workbuddy", "raccoon"})
        self.assertEqual(json.loads(plugin_list.read_text()), {"plugins": [
            {"spec": str(installed / slug), "autoUpdate": "off", "off": True} for slug in app.MAGPIE_PLUGINS["packages"]
        ]})
        for slug in app.MAGPIE_PLUGINS["packages"]:
            self.assertEqual((installed / slug / "LICENSE").read_bytes(), b"MIT fixture\n")
            self.assertFalse((installed / slug / "test.mjs").exists())
        self.assertTrue((installed / "qoder/LICENSE-CLIProxyAPI").is_file())
        trae = installed / "trae"
        self.assertEqual({p.relative_to(trae).as_posix() for p in trae.rglob("*") if p.is_file()},
                         {"package.json", "index.mjs", "opencode.mjs", "opencode2.mjs", "README.md", "LICENSE",
                          "agentv3.mjs", "v5bridge.mjs", "v5template.json", "THIRD_PARTY_NOTICES.md",
                          "LICENSES/Apache-2.0.txt"})
        for path in (".paseo/initial-password", ".paseo/server-id", ".paseo/daemon-keypair.json",
                     ".config/magpie-windows-web/web-key", ".config/magpie/plugin-auth.json", ".config/opencode"):
            self.assertFalse((home / path).exists(), path)
        self.assertEqual(stat.S_IMODE((home / ".paseo/config.json").stat().st_mode), 0o600)

    def test_better_paseo_manifest_and_runtime_required(self):
        directory = self.tmp / "better-paseo"
        manifest = better_paseo_fixture(directory)
        self.enterContext(patch.object(app, "BETTER_PASEO_TREE", app.better_paseo_digest(directory)))
        app.check_better_paseo(directory)
        manifest["requirements"]["paseo"] = ">=0.21.0"
        file(directory / "paseo-plugin.json", json.dumps(manifest).encode())
        with self.assertRaisesRegex(ValueError, "Paseo 兼容"):
            app.check_better_paseo(directory)
        better_paseo_fixture(directory)
        (directory / "LICENSE").unlink()
        with self.assertRaisesRegex(ValueError, "LICENSE"):
            app.check_better_paseo(directory)
        better_paseo_fixture(directory)
        file(directory / "server/tasks-chunk.ts", b"tampered")
        with self.assertRaisesRegex(ValueError, "运行时摘要"):
            app.check_better_paseo(directory)
        better_paseo_fixture(directory)
        (directory / "server/extra").symlink_to("tasks-chunk.ts")
        with self.assertRaisesRegex(ValueError, "链接"):
            app.check_better_paseo(directory)

    def test_missing_magpie_plugin_notice_is_rejected(self):
        community = self.tmp / "community"
        magpie_fixture(community, omit=("qoder", "LICENSE-CLIProxyAPI"))
        bundle = self.tmp / "community.tar.gz"
        archive(community, bundle)
        with self.assertRaisesRegex(ValueError, "缺少必要文件或许可"):
            app.prepare_magpie_plugins(bundle, self.tmp)
        self.assertFalse((self.tmp / "magpie-plugins.json").exists())

    def test_magpie_lock_rejects_duplicate_or_unsafe_names(self):
        spec = app.MAGPIE_PLUGINS["packages"]["trae"]
        for name in ("index.mjs", "LICENSE", "LICENSES/Apache-2.0.txt", "../x", "/x", "LICENSES/../x",
                     "LICENSES//x", "LICENSES\\x", "LICENSES"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "路径异常|清单重复"):
                app.magpie_files("trae", dict(spec, notices=[*spec["notices"], name]))

    def test_magpie_archive_rejects_missing_links_duplicates_and_wrong_entry(self):
        for case in ("missing", "link", "parent", "duplicate", "escape", "exports", "files"):
            with self.subTest(case=case):
                stage = self.tmp / case
                source = stage / "community"
                magpie_fixture(source)
                plugin = source / f"plugins-{app.MAGPIE_PLUGINS_REV}/packages/trae"
                notice = plugin / "LICENSES/Apache-2.0.txt"
                if case in ("missing", "link"):
                    notice.unlink()
                    if case == "link":
                        notice.symlink_to("../README.md")
                elif case == "parent":
                    notice.parent.rename(plugin / "other")
                    notice.parent.symlink_to("other")
                elif case in ("exports", "files"):
                    manifest = plugin / "package.json"
                    pkg = json.loads(manifest.read_bytes())
                    pkg[case] = {".": "./index.mjs"} if case == "exports" else [*pkg["files"], "test.mjs"]
                    manifest.write_text(json.dumps(pkg))
                bundle = stage / "plugins.tar.gz"
                with tarfile.open(bundle, "w:gz") as out:
                    out.add(plugin.parents[1], arcname=plugin.parents[1].name)
                    if case in ("duplicate", "escape"):
                        out.add(notice, arcname=notice.relative_to(source) if case == "duplicate" else "../x")
                with self.assertRaisesRegex(ValueError, "Magpie"):
                    app.prepare_magpie_plugins(bundle, stage)
                self.assertFalse((stage / "magpie-plugins").exists())

    def test_dsh_wrapper_selects_separate_node_for_command_and_children(self):
        node = file(self.tmp / ".local/lib/dsh/node/bin/node", b"""#!/bin/sh
printf '%s\\n' "$(command -v node)" "$@"
""", 0o755)
        entry = self.tmp / ".local/share/pnpm/debian13-agent-apps/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
        result = subprocess.check_output(("/bin/sh", str(ASSETS / "dsh"), "--profile", "acp"),
                                         env={"HOME": str(self.tmp), "PATH": "/usr/bin:/bin"}, text=True)
        self.assertEqual(result.splitlines(), [str(node), str(entry), "--profile", "acp"])

    def test_missing_tampered_and_wrong_upstream_inputs_fail(self):
        stage = self.tmp / "stage"
        stage.mkdir()
        manifest = self.tmp / "SHA256SUMS"
        input_file = file(self.tmp / "native")
        digest = sha(input_file)
        manifest.write_text(f"{digest}  native\n")
        with patch.object(app, "FILES", {"native": "example", "model": "example-model"}):
            with self.assertRaisesRegex(ValueError, "缺少必需输入.*model"):
                app.snapshot(self.tmp, stage)
        with patch.object(app, "FILES", {"native": "example"}):
            with patch.object(app, "UPSTREAM_SHA256", {"example": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "固定上游"):
                    app.snapshot(self.tmp, stage)
            self.assertEqual(list(stage.iterdir()), [])
            input_file.write_text("被修改")
            with self.assertRaisesRegex(ValueError, "SHA256 不匹配"):
                app.snapshot(self.tmp, stage)

    def test_archive_with_writer_below_symlink_is_rejected(self):
        data = self.tmp / "archive"
        with tarfile.open(data, "w") as out:
            link = tarfile.TarInfo("linked")
            link.type = tarfile.SYMTYPE
            link.linkname = ".."
            out.addfile(link)
            out.addfile(tarfile.TarInfo("linked/escape"))
        with self.assertRaisesRegex(ValueError, "父路径"):
            app.unpack(data, self.tmp / "dest")
        self.assertFalse((self.tmp / "escape").exists())

    def load_password(self):
        # 无 python3-bcrypt 的开发机依然验证运行时分支；在具备它的环境使用真实实现。
        try:
            import bcrypt
        except ImportError:
            def hashpw(password, salt):
                return hashlib.sha256(salt + password).hexdigest().encode()
            bcrypt = SimpleNamespace(hashpw=hashpw, gensalt=lambda rounds: b"fixture" if rounds == 12 else None,
                                     checkpw=lambda password, digest: hashpw(password, b"fixture") == digest)
        with patch.dict(sys.modules, {"bcrypt": bcrypt}):
            return load("paseo_password", "paseo-password")

    def test_password_console_modes_and_per_copy_state(self):
        helper = self.load_password()
        dirs = [self.tmp / n for n in ("first-copy", "second-copy")]
        for state in dirs:
            state.mkdir(mode=0o700)
            file(state / "config.json", (ASSETS / "paseo.json").read_bytes(), 0o600)
            out = io.StringIO()
            with (contextlib.redirect_stdout(out),
                  patch.object(helper, "changed_password", return_value=False) as changed):
                self.assertEqual(helper.run(state, "first", tty=False), 0)
                self.assertFalse((state / "initial-password").exists())
                with self.assertRaisesRegex(ValueError, "交互式终端"):
                    helper.run(state, "show", tty=False)
                self.assertEqual(helper.run(state, "first", tty=True), 0)
                with self.assertRaisesRegex(ValueError, "先设置"):
                    helper.run(state, "init", tty=False)
                self.assertFalse((state / "initial-password").exists())
                changed.return_value = True
                helper.run(state, "init", tty=False)
                self.assertFalse(out.getvalue())
                helper.run(state, "first", tty=True)
                password = (state / "initial-password").read_text().strip()
                self.assertIn(password, out.getvalue())
                self.assertNotIn("停止登录时显示", out.getvalue())
                self.assertNotIn(password, (state / "config.json").read_text())
                helper.run(state, "hide", tty=True)
                out.seek(0)
                out.truncate()
                helper.run(state, "first", tty=True)
                self.assertFalse(out.getvalue())
                helper.run(state, "show", tty=True)
                self.assertIn(password, out.getvalue())
                (state / "initial-password").chmod(0o644)
                with self.assertRaisesRegex(ValueError, "权限无效"):
                    helper.run(state, "show", tty=True)
                (state / "initial-password").chmod(0o600)
            self.assertFalse((state / "server-id").exists())
            self.assertFalse((state / "daemon-keypair.json").exists())
            for name in ("initial-password", "config.json"):
                self.assertEqual(stat.S_IMODE((state / name).stat().st_mode), 0o600)
        for name in ("initial-password", "config.json"):
            self.assertNotEqual((dirs[0] / name).read_bytes(), (dirs[1] / name).read_bytes())
        secret = dirs[0] / "initial-password"
        secret.unlink()
        secret.symlink_to(dirs[1] / "initial-password")
        with (patch.object(helper, "changed_password", return_value=True), self.assertRaises(OSError)):
            helper.run(dirs[0], "init", tty=False)
        for status, expected in (("agent P 01/01/1970", False), ("agent P 1970-01-01", False),
                                 ("agent L 12/10/2026", False), ("agent P 12/10/2026", True)):
            result = SimpleNamespace(returncode=0, stdout=status + " 0 99999 7 -1\n")
            with patch.object(helper.subprocess, "run", return_value=result):
                self.assertEqual(helper.changed_password(), expected)

    def check_restart(self, lock, unit):
        def restart(command, *, check):
            self.assertEqual(command, ["/usr/bin/systemctl", "--user", "restart", unit])
            self.assertTrue(check)
            with lock.open() as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise subprocess.CalledProcessError(1, command)
        return restart

    def test_paseo_change_and_restart_failure(self):
        helper = self.load_password()
        state = self.tmp / "paseo"
        state.mkdir(mode=0o700)
        config = file(state / "config.json", (ASSETS / "paseo.json").read_bytes(), 0o600)
        secret = "测试-password"
        output = io.StringIO()
        with (patch.object(helper, "changed_password", return_value=True),
              contextlib.redirect_stdout(output),
              patch.object(helper.getpass, "getpass") as prompt,
              patch.object(helper.subprocess, "run", side_effect=self.check_restart(
                  state / ".debian13-init.lock", "paseo.service")) as restart):
            helper.run(state, "init", False)
            before = config.read_bytes()
            with self.assertRaisesRegex(ValueError, "交互式终端"):
                helper.run(state, "change", False)
            prompt.assert_not_called()
            for values in (["a", "b"], ["密" * 25] * 2, [""] * 2):
                prompt.side_effect = values
                with self.assertRaises(ValueError):
                    helper.run(state, "change", True)
            self.assertEqual(config.read_bytes(), before)
            restart.assert_not_called()
            prompt.side_effect = [secret] * 2
            with self.assertRaisesRegex(ValueError, "已保存.*just -g service paseo restart"):
                helper.run(state, "change", True)
            restart.assert_called_once()
            self.assertFalse((state / "initial-password").exists())
            hashed = json.loads(config.read_text())["daemon"]["auth"]["password"]
            self.assertTrue(helper.bcrypt.checkpw(secret.encode(), hashed.encode()))
            if hasattr(helper.bcrypt, "__version__"):
                self.assertTrue(hashed.startswith("$2b$12$"))
            after = config.read_bytes()
            helper.run(state, "init", False)
            helper.run(state, "first", True)
            with self.assertRaisesRegex(ValueError, "已更改"):
                helper.run(state, "show", True)
            self.assertEqual(config.read_bytes(), after)
            self.assertFalse(output.getvalue())
            self.assertTrue(all(secret.encode() not in path.read_bytes() for path in state.iterdir()))

    def test_magpie_password_console_change_and_restart_failure(self):
        state = self.tmp / "web"
        output = io.StringIO()
        secret = "custom-web_key"
        with (contextlib.redirect_stdout(output),
              patch.object(bridge.getpass, "getpass") as prompt,
              patch.object(bridge.subprocess, "run", side_effect=self.check_restart(
                  state / ".init.lock", "magpie-windows-web.service")) as restart):
            bridge.password(state, "first", False)
            for mode in ("show", "change"):
                with self.assertRaisesRegex(ValueError, "交互式终端"):
                    bridge.password(state, mode, False)
            prompt.assert_not_called()
            self.assertFalse(state.exists())
            bridge.password(state, "first", True)
            original = bridge.read_web_key(state)
            self.assertEqual(len(original), 43)
            self.assertIn(original, output.getvalue())
            self.assertNotIn("停止登录时显示", output.getvalue())
            output.seek(0)
            output.truncate()
            for values in (["a", "b"], [""] * 2, ["a&k=b"] * 2, ["a\nb"] * 2, ["a#x"] * 2):
                prompt.side_effect = values
                with self.assertRaises(ValueError):
                    bridge.password(state, "change", True)
            self.assertEqual(bridge.read_web_key(state), original)
            restart.assert_not_called()
            prompt.side_effect = [secret] * 2
            with self.assertRaisesRegex(RuntimeError, "已保存.*just -g service magpie restart"):
                bridge.password(state, "change", True)
            restart.assert_called_once()
            self.assertEqual(bridge.initialize_web_key(state), secret)
            self.assertEqual(stat.S_IMODE((state / "web-key").stat().st_mode), 0o600)
            bridge.password(state, "first", True)
            self.assertFalse(output.getvalue())
            bridge.password(state, "show", True)
            self.assertIn(secret, output.getvalue())
            other = self.tmp / "other"
            bridge.password(other, "hide", True)
            bridge.password(other, "first", True)
            self.assertFalse((other / "web-key").exists())

    def test_magpie_key_log_redaction_and_browser_stdin(self):
        private = self.tmp / "one"
        with self.assertRaises(FileNotFoundError):
            bridge.read_web_key(private)
        self.assertFalse(private.exists())
        key = bridge.initialize_web_key(private)
        self.assertEqual(key, bridge.read_web_key(private))
        self.assertEqual(key, bridge.initialize_web_key(private))
        self.assertNotEqual(key, bridge.initialize_web_key(self.tmp / "two"))
        self.assertEqual(stat.S_IMODE((private / "web-key").stat().st_mode), 0o600)
        self.assertEqual(bridge.redact(f"key={key} http://localhost/?k={key}\n", key),
                         "key=[REDACTED] http://localhost/?k=[REDACTED]\n")
        file(self.tmp / "powershell.exe", mode=0o755)
        with (patch.dict(os.environ, PATH=str(self.tmp)), patch.object(bridge.os, "access", return_value=False) as access,
              patch.object(bridge.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run):
            with self.assertRaisesRegex(RuntimeError, "向导选 3.*手动绑定"):
                bridge.open_browser(key)
            run.assert_not_called()
            access.assert_called_once_with("/usr/local/bin/powershell.exe", os.X_OK)
            access.return_value = True
            bridge.open_browser(key)
        self.assertEqual(run.call_args.args[0][0], "/usr/local/bin/powershell.exe")
        self.assertNotIn(key, str(run.call_args.args))
        self.assertEqual(run.call_args.kwargs["input"], f"http://localhost:3431/?k={key}\n")
        (private / "web-key").chmod(0o640)
        with self.assertRaisesRegex(ValueError, "权限无效"):
            bridge.read_web_key(private)
        (private / "web-key").unlink()
        (private / "web-key").symlink_to(self.tmp / "two/web-key")
        with self.assertRaises(OSError):
            bridge.read_web_key(private)

    def test_magpie_serve_pins_both_endpoints_and_preserves_proxy(self):
        fixture = file(self.tmp / "magpie-fixture", b"""#!/bin/sh
printf '%s\\n' "$1" "$2" "$MAGPIE_ADDR" "$MAGPIE_NO_STATS" "$MAGPIE_OTEL_ENABLED" "$HTTP_PROXY" "$MAGPIE_WEB_KEY"
exit 1
""", mode=0o755)
        out = io.StringIO()
        with patch.dict(os.environ, {"HTTP_PROXY": ""}), contextlib.redirect_stdout(out):
            with self.assertRaisesRegex(RuntimeError, "状态：1"):
                bridge.serve(fixture, "tiny-test-key")
        self.assertEqual(out.getvalue().splitlines(),
                         ["serve", "--web=127.0.0.1:3431", "127.0.0.1:3426", "1", "0", "", "[REDACTED]"])


if __name__ == "__main__":
    unittest.main()
