"""只用私有合成缓存验证无特权装配，不访问真实镜像或下载源。"""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("archive_apps", PROJECT / "lib/archive_apps.py")
archive = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(archive)
fixture = runpy.run_path(str(PROJECT / "tests/test_profile_inputs.py"))["fixture"]
load = runpy.run_path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def node_fixture(path, version):
    root = f"node-v{version}-linux-x64"
    with tarfile.open(path, "w:xz") as out:
        for name in ("bin/node", "LICENSE", "lib/node_modules/npm/bin/npm-cli.js", "lib/node_modules/npm/bin/npx-cli.js"):
            entry = tarfile.TarInfo(f"{root}/{name}")
            entry.size, entry.mode = 1, 0o755
            out.addfile(entry, io.BytesIO(b"x"))
        for name in ("npm", "npx"):
            entry = tarfile.TarInfo(f"{root}/bin/{name}")
            entry.type = tarfile.SYMTYPE
            entry.linkname = f"../lib/node_modules/npm/bin/{name}-cli.js"
            out.addfile(entry)


def bundle(repo, cache, role):
    repo.mkdir()
    git = archive._git
    git(repo, "init", "--quiet")
    if role == "p10k":
        (repo / "gitstatus").mkdir()
        (repo / "gitstatus/build.info").write_bytes(b"fixture")
    leaf = "zinit.zsh" if role == "zinit" else "powerlevel10k.zsh-theme"
    (repo / leaf).write_text(role)
    (repo / "link").symlink_to(leaf)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", role)
    commit = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "update-ref", archive.PIN, commit)
    git(repo, "bundle", "create", str(cache / (commit + ".bundle")), archive.PIN)
    return commit


class ArchiveApps(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="archive-apps-")))
        self.cache = self.root / "cache"
        self.apps = self.cache / "apps"
        self.apps.mkdir(parents=True)
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)

    def test_license_pack_has_stable_header_and_digest(self):
        (self.work / "license.txt").write_bytes(b"fixture")
        first, second = self.root / "licenses.tar.gz", self.root / "second.tar.gz"
        archive._pack(self.work, first)
        os.utime(self.work / "license.txt", (123, 123))
        archive._pack(self.work, second)
        self.assertEqual(first.read_bytes()[4:8], bytes(4))
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first) as packed:
            self.assertEqual(packed.extractfile("license.txt").read(), b"fixture")

    def inputs(self, profile="agent"):
        builder = load(str(archive.LIB / "app_inputs.py"))
        app = builder["app"]
        roles = app.selected_roles(profile)
        for role in roles & app.UPSTREAM_SHA256.keys():
            path = self.apps / builder["NAMES"][role]
            if role in ("node", "node-dsh"):
                node_fixture(path, app.NODE if role == "node" else app.NODE_DSH)
            else:
                fixture(path, role)
            app.UPSTREAM_SHA256[role] = app.digest(path)
        if profile != "full":
            for role in app.COMMITS:
                app.COMMITS[role] = bundle(self.root / role, self.apps, role)
        for role in app.license_roles(roles) & builder["NOTICES"].keys() | {"uv-apache"}:
            data = role.encode()
            builder["NOTICES"][role] = ("fixture", sha(data))
            (self.apps / f"license-{role}-{sha(data)}.txt").write_bytes(data)
        for name in builder["SOURCES"]:
            builder["SOURCES"][name] = ("fixture", sha(name.encode()))
            (self.apps / name).write_text(name)
        app.LIBGIT2_SHA256 = builder["SOURCES"][app.LIBGIT2_SOURCE][1]
        app.LIGHTPANDA_SOURCE_SHA256 = builder["SOURCES"][app.LIGHTPANDA_SOURCE][1]
        app.LIGHTPANDA_LICENSE_SHA256 = builder["NOTICES"]["lightpanda"][1]
        components = self.cache / "components"
        components.mkdir()
        packages = {}
        for name in ("chezmoi", "codex"):
            data = b"\x7fELF\x02\x01" + bytes(10) + b"\x02\x00\x3e\x00" + name.encode()
            path = components / (name + ".tar.gz")
            with tarfile.open(path, "w:gz") as out:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                out.addfile(entry, io.BytesIO(data))
            licenses = {}
            for suffix in (("LICENSE", "NOTICE") if name == "codex" else ("LICENSE",)):
                leaf = f"{name}.{suffix}"
                (components / leaf).write_text(leaf)
                licenses[leaf] = {"url": "fixture", "sha256": sha(leaf.encode())}
            packages[name] = dict(url=f"https://example.invalid/{path.name}", member=name, version="fixture",
                                  licenses=licenses, download_sha256=app.digest(path), sha256=sha(data))
        lock = self.root / "components.lock.json"
        lock.write_text(json.dumps({"packages": packages}))

        def modules(path, **kwargs):
            if Path(path).name == "app_inputs.py":
                return builder
            module = load(path, **kwargs)
            if Path(path).name == "team.py":
                module["LOCK"] = module["installation"].__globals__["LOCK"] = lock
            return module

        self.enterContext(patch.object(runpy, "run_path", modules))
        return builder

    @unittest.skipIf(os.geteuid() == 0, "普通账号装配")
    def test_offline_trees(self):
        app = self.inputs()["app"]
        before = {p: (p.stat().st_mtime_ns, sha(p.read_bytes())) for p in self.cache.rglob("*") if p.is_file()}
        hostile = self.root / "gitconfig"
        hostile.write_text("[invalid")
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(hostile), "GIT_DIR": str(self.root),
                                                  "GIT_ALLOW_PROTOCOL": "https", "TAR_OPTIONS": "--invalid"}))
        for distro, slug in (("debian-13", "debian13-agent"), ("ubuntu-24.04", "ubuntu2404-agent")):
            for profile in ("core", "agent"):
                with self.subTest(distro=distro, profile=profile):
                    work = self.work / f"{slug}-{profile}"
                    work.mkdir(mode=0o700)
                    items = archive.prepare(self.cache, work, distro, profile)
                    self.assertTrue(all(not key.startswith("/") and ".." not in Path(key).parts for key in items))
                    for data, _, _, _ in items.values():
                        if isinstance(data, Path):
                            self.assertTrue(data.is_relative_to(work) and data.is_file(), data)
                    home = "home/agent/"
                    local = home + ".local/"
                    git = local + "share/zinit/zinit.git/"
                    self.assertIn(git + ".git/objects", items)
                    self.assertEqual(items[git + "link"], (None, 0o777, 1000, "zinit.zsh"))
                    self.assertNotIn(str(work), items[git + ".git/config"][0].read_text())
                    self.assertEqual(items[local + "bin/bunx"], (None, 0o777, 1000, "bun"))
                    self.assertEqual(items[local + "bin/lightpanda"][1:], (0o755, 1000, None))
                    node = local + f"share/mise/installs/node/{app.NODE}/bin/"
                    self.assertEqual(items[node + "npm"][3], "../lib/node_modules/npm/bin/npm-cli.js")
                    self.assertTrue(items[node + "node"][1] & 0o100)
                    self.assertIn(local + f"share/doc/{slug}-apps/node.txt", items)
                    self.assertIn(f"usr/local/bin/{slug}-setup", items)
                    self.assertEqual(items["usr/local/bin/chezmoi"][1:], (0o755, 0, None))
                    self.assertEqual(items[home + ".npmrc"][1:], (0o600, 1000, None))
                    for key in (local + "bin/opencode", local + "bin/rtk", f"usr/local/share/{slug}/optional/codex"):
                        self.assertEqual(key in items, profile == "agent")
                    self.assertFalse(any(".paseo" in key or "magpie" in key for key in items))
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, sha(p.read_bytes()))
                                  for p in self.cache.rglob("*") if p.is_file()})

    def test_reject_cache_aliases_and_bad_digest(self):
        original = self.root / "original"
        original.write_bytes(b"fixture")
        with archive._directory(self.apps) as fd:
            with self.assertRaises(FileNotFoundError):
                archive._copy(fd, "missing", self.work / "missing", "0" * 64)
            (self.apps / "link").symlink_to(original)
            with self.assertRaises(OSError):
                archive._copy(fd, "link", self.work / "link", sha(b"fixture"))
            (self.apps / "alias").hardlink_to(original)
            with self.assertRaises(ValueError):
                archive._copy(fd, "alias", self.work / "alias", sha(b"fixture"))
            (self.apps / "wrong").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                archive._copy(fd, "wrong", self.work / "wrong", sha(b"fixture"))
        (self.root / "link").symlink_to(self.cache)
        with self.assertRaises(OSError), archive._directory(self.root / "link/apps"):
            self.fail("不能穿过缓存目录链接")

    def test_reject_wrong_pin(self):
        commit = bundle(self.root / "repo", self.apps, "zinit")
        wrong = "0" * 40
        (self.apps / (commit + ".bundle")).rename(self.apps / (wrong + ".bundle"))
        with archive._directory(self.apps) as fd, self.assertRaisesRegex(ValueError, "提交"):
            archive._bundle(fd, self.work, self.work / "bundle", wrong)

    @unittest.skipIf(os.geteuid() == 0, "普通账号装配")
    def test_reject_corrupt_component(self):
        self.inputs()
        (self.cache / "components/codex.tar.gz").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "codex.tar.gz.*SHA-256"):
            archive.prepare(self.cache, self.work, "ubuntu-24.04", "agent")

    def test_runtime_boundary_and_unsafe_work(self):
        with self.assertRaisesRegex(ValueError, "运行时"):
            archive.prepare(self.cache, self.work, "debian-13", "full")
        with self.assertRaisesRegex(ValueError, "运行时"):
            archive.prepare(self.cache, self.work, "debian-13", "agent", self.root)
        names = load(str(archive.LIB / "app_inputs.py"))["NAMES"]
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        (runtime / names["npm-apps"]).write_bytes(b"fixture")
        with self.assertRaisesRegex(ValueError, "两个"):
            archive._runtime(runtime, self.work, names)
        (runtime / names["better-paseo"]).symlink_to(names["npm-apps"])
        with self.assertRaises(OSError):
            archive._runtime(runtime, self.work, names)
        (self.work / "existing").touch()
        with self.assertRaisesRegex(ValueError, "私有"):
            archive.prepare(self.cache, self.work, "debian-13", "core")

    def full_runtime(self, builder):
        app, names = builder["app"], builder["NAMES"]
        helpers = load(str(PROJECT / "tests/test_apps.py"))
        put, pack = helpers["file"], helpers["archive"]
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        helpers["magpie_fixture"](self.root / "plugins")
        plugins = self.apps / names["magpie-plugins"]
        pack(self.root / "plugins", plugins)
        app.UPSTREAM_SHA256["magpie-plugins"] = app.digest(plugins)
        for leaf in app.MODEL_SHA256:
            digest = sha(leaf.encode())
            app.MODEL_SHA256[leaf] = digest
            put(self.apps / f"astrlink-{digest}-{Path(leaf).name}", leaf.encode())
        plugin = self.root / "better"
        helpers["better_paseo_fixture"](plugin)
        app.BETTER_PASEO_TREE = app.better_paseo_digest(plugin)
        pack(plugin, runtime / names["better-paseo"])

        npm = self.root / "npm"
        for name, packages in (("paseo", {"@getpaseo/cli": app.PASEO, "@getpaseo/server": app.PASEO,
                                          "@opencode/client": app.OPENCODE_CLIENT}),
                               ("dsh", {"@deepseek-ai/dsh": app.DSH})):
            put(npm / name / "package.json", b"{}")
            entries = {}
            for package, version in packages.items():
                path = "node_modules/" + package
                entries[path] = {"version": version, "integrity": app.NPM_INTEGRITY.get(package)}
                put(npm / name / path / "package.json", json.dumps(dict(name=package, version=version)).encode())
            put(npm / name / "package-lock.json", json.dumps({"packages": entries}).encode())
            put(npm / name / "node_modules/.bin" / name, mode=0o755)
        for leaf in ("@getpaseo/server/dist/server/web-ui/index.html", "@opencode/client/dist/promise/service.js",
                     "node-pty/prebuilds/pty.node"):
            put(npm / "paseo/node_modules" / leaf)
        put(npm / "dsh/node_modules/@deepseek-ai/dsh/lib/bin.js")
        put(npm / "dsh/node_modules/@deepseek-ai/dsh/LICENSE", b"fixture")
        builder["_licenses"].__globals__["DSH_LICENSE_SHA256"] = sha(b"fixture")
        pack(npm, runtime / names["npm-apps"])
        return runtime

    @unittest.skipIf(os.geteuid() == 0, "普通账号装配")
    def test_full_runtime_and_templates(self):
        builder = self.inputs("full")
        runtime = self.full_runtime(builder)

        def checkout(source, directory, commit, repos):
            directory.mkdir()
            (directory / "gitstatus").mkdir()
            leaf = "zinit.zsh" if source.name == "zinit" else "powerlevel10k.zsh-theme"
            (directory / leaf).write_text(commit)

        # 此用例只替代 Git 与独立组件来源，保留真实许可检查、应用解包和项目模板渲染。
        self.enterContext(patch.object(archive, "_bundle", lambda fd, tmp, dest, ref: dest.write_text(ref)))
        self.enterContext(patch.object(archive, "_checkout", checkout))
        self.enterContext(patch.object(archive, "_components", lambda c, s, w, team, p: team["payload"]()))
        self.enterContext(patch.object(archive, "_skills", return_value={}))
        for distro, slug in (("debian-13", "debian13-agent"), ("ubuntu-24.04", "ubuntu2404-agent")):
            with self.subTest(distro=distro):
                work = self.work / slug
                work.mkdir(mode=0o700)
                items = archive.prepare(self.cache, work, distro, "full", runtime)
                for name in (".paseo", ".config/magpie", ".config/magpie/library", ".config/opencode/skills",
                             ".local/share/chezmoi", ".config/" + slug):
                    self.assertEqual(items["home/agent/" + name], (None, 0o700, 1000, None))
                local = "home/agent/.local/"
                docs = local + f"share/doc/{slug}-apps/"
                self.assertEqual(items[docs + "node.txt"][0].read_bytes(), b"xx")
                self.assertEqual(items[docs + "dsh.txt"][0].read_bytes(), b"fixture")
                self.assertIn(slug.encode(), items[local + "bin/dsh"][0])
                self.assertEqual(items[local + "share/pnpm/bin/paseo"][3],
                                 f"../{slug}-apps/paseo/node_modules/.bin/paseo")
                for unit in ("paseo.service", "magpie-windows-web.service"):
                    link = "home/agent/.config/systemd/user/default.target.wants/" + unit
                    self.assertEqual(items[link][3], "../" + unit)
                self.assertTrue(any(name.endswith("/model_int8.onnx") for name in items))
                self.assertTrue(any(name.startswith("home/agent/.config/opencode/skills/") and
                                    item[3].startswith("/home/agent/.config/magpie/library/skills/")
                                    for name, item in items.items()))
        next(self.apps.glob("astrlink-*-model_int8.onnx")).write_bytes(b"corrupt")
        invalid = self.work / "invalid"
        invalid.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "model_int8.onnx.*SHA-256"):
            archive.prepare(self.cache, invalid, "debian-13", "full", runtime)


if __name__ == "__main__":
    unittest.main()
