"""用合成制品跑选材、校验和发布，不联网、不运行制品或真实系统安装。"""

import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
LIB = PROJECT / "lib"
PROFILES = LIB / "profiles.py"
plan = runpy.run_path(str(PROFILES))["plan"]


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load(LIB / "app_inputs.py")
reproduce = load(LIB / "reproduce.py")


class ProfileInputs(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="profile-inputs-")))

    def test_plans(self):
        core = {"mise", "node", "pnpm", "bun", "uv", "lightpanda", "gitstatusd", "zinit", "p10k", "licenses"}
        self.assertEqual(plan("core")["roles"], core)
        self.assertEqual(plan("agent")["roles"], core | {"opencode", "rtk"})
        self.assertEqual(plan("full")["roles"], set(builder.app.FILES.values()))
        for profile in ("core", "agent", "full"):
            output = subprocess.check_output([sys.executable, "-IB", PROFILES, profile])
            self.assertEqual(json.loads(output), json.loads(json.dumps(plan(profile), default=sorted)))
        with self.assertRaises(ValueError):
            plan("")
        with patch.object(builder.app, "ASSETS", self.root / "assets/apps"):
            self.assertEqual(builder.app.selected_roles("full"), set(builder.app.FILES.values()))
            with self.assertRaises(FileNotFoundError):
                builder.app.selected_roles("agent")

    def test_missing_selected_package_stops_before_download(self):
        (self.root / "lib").mkdir()
        shutil.copyfile(PROFILES, self.root / "lib/profiles.py")
        (self.root / "components.lock.json").write_text('{"packages":{"chezmoi":{}}}')
        with (patch.object(reproduce, "PROJECT", self.root), patch.object(os, "geteuid", return_value=1000),
              patch.object(reproduce, "obtain", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "codex")):
            reproduce.build(self.root, self.root / "cache", "-", "-", "debian-13", "agent", "apps")

    def test_separate_phases(self):
        for distro in ("debian-13", "ubuntu-24.04"):
            for profile in ("core", "agent", "full"):
                with self.subTest(distro=distro, profile=profile):
                    self.phases(distro, profile)

    def phases(self, distro, profile):
        work = self.root / f"{distro}-{profile}"
        work.mkdir()
        cache = work / "cache"
        base = work / "fixture"
        base.write_bytes(b"fixture")
        args = (work, cache, reproduce.TARGETS["NOBLE_BASE"], reproduce.TARGETS["NOBLE_SHA256"], distro, profile)
        prepare = Mock(side_effect=lambda *a, **kw: (work / "out").mkdir())
        with (patch.object(os, "geteuid", return_value=1000),
              patch.object(reproduce, "obtain", return_value=base) as obtain,
              patch.object(reproduce, "system") as system,
              patch.dict(reproduce.COMPONENTS, prepare=prepare),
              patch.object(runpy, "run_path") as loader):
            reproduce.build(*args, "system")
            loader.assert_not_called()
            system.assert_called_once_with(work / "inputs", cache / "system", distro)
            obtain.assert_called_once()
            self.assertFalse((cache / "apps").exists())
            modules = {"app_inputs.py": {"build": Mock()}, "profiles.py": {"plan": plan},
                       "prepare_skills.py": {"prepare": Mock(),
                                             "LOCK": PROJECT / "assets/apps/magpie-skills.lock.json"}}
            loader.side_effect = lambda path: modules[Path(path).name]
            with patch.object(reproduce, "locked_target", side_effect=AssertionError):
                reproduce.build(*args, "apps")
            self.assertEqual(obtain.call_count, 1)
            self.assertEqual(system.call_count, 1)
            modules["app_inputs.py"]["build"].assert_called_once_with(work / "inputs", cache / "apps", obtain, profile)
            prepared = prepare.call_args.args
            names = {"core": {"chezmoi"}, "agent": {"chezmoi", "codex"},
                     "full": {"chezmoi", "codex", "agy", "mihomo", "zashboard"}}
            self.assertEqual(prepared[1].keys(), names[profile])
            self.assertEqual(bool(prepared[4]), profile == "full")
            self.assertEqual(modules["prepare_skills.py"]["prepare"].called, profile == "full")

    def test_lean_inputs_and_install(self):
        for profile in ("core", "agent"):
            work = self.root / profile
            inputs = work / "inputs"
            inputs.mkdir(parents=True)
            cache = work / "cache"
            cache.mkdir()
            roles = plan(profile)["roles"]
            upstream = builder.app.UPSTREAM_SHA256
            files = {builder.NAMES[r]: upstream[r] for r in roles & upstream.keys()}
            notices = {f"license-{r}-{sha}.txt": sha for r, (_, sha) in builder.NOTICES.items()
                       if r in roles or r == "uv-apache"}
            expected = files | notices | {name: sha for name, (_, sha) in builder.SOURCES.items()}

            def obtain(directory, name, url, digest):
                self.assertEqual(expected.pop(name), digest)
                path = directory / name
                fixture(path, builder.app.FILES.get(name))
                return path

            def bundle(work, cache, output, env, url, commit):
                output.write_text(commit)

            with patch.object(builder, "_bundle", bundle), patch.object(builder, "_npm", side_effect=AssertionError):
                builder.build(inputs, cache, obtain, profile)
            self.assertFalse(expected)
            self.assertEqual({p.name for p in inputs.iterdir()}, {builder.NAMES[r] for r in roles} | {"SHA256SUMS"})
            for distro in ("debian-13", "ubuntu-24.04"):
                with self.subTest(distro=distro, profile=profile):
                    self.install(inputs, work / distro, profile, distro)

    def install(self, inputs, root, profile, distro):
        # 与 chroot 相同的相对布局，只提供精简档位实际需要的配置。
        assets = root / "assets/apps"
        assets.mkdir(parents=True)
        (root / "lib").mkdir()
        shutil.copyfile(PROFILES, root / "lib/profiles.py")
        for name in ("magpie-plugins.lock.json", "mise.toml", "npmrc", "bunfig.toml", "uv.toml", "pip.conf"):
            shutil.copyfile(builder.app.ASSETS / name, assets / name)
        script = assets / "provision.py"
        script.write_bytes(reproduce.TARGETS["render"]((builder.app.ASSETS / script.name).read_bytes(), distro))
        app = load(script)
        roles = app.selected_roles(profile)
        raw, stage, home = root / "raw", root / "stage", root / "home"
        for directory in (raw, stage, home):
            directory.mkdir()
        with self.assertRaisesRegex(ValueError, "固定上游"):
            app.snapshot(inputs, raw, roles)
        app.UPSTREAM_SHA256 = {r: app.digest(inputs / builder.NAMES[r]) for r in roles & app.UPSTREAM_SHA256.keys()}
        app.LIBGIT2_SHA256 = app.digest(inputs.parent / "cache" / app.LIBGIT2_SOURCE)
        app.LIGHTPANDA_SOURCE_SHA256 = app.digest(inputs.parent / "cache" / app.LIGHTPANDA_SOURCE)
        app.LIGHTPANDA_LICENSE_SHA256 = app.digest(
            inputs.parent / "cache" / f"license-lightpanda-{app.LIGHTPANDA_LICENSE_SHA256}.txt")
        missing = inputs / builder.NAMES["opencode" if profile == "agent" else "mise"]
        missing.rename(root / missing.name)
        with self.assertRaisesRegex(ValueError, "缺少必需输入"):
            app.snapshot(inputs, raw, roles)
        (root / missing.name).rename(missing)
        app.snapshot(inputs, raw, roles)

        def checkout(source, directory, commit, stage):
            self.assertEqual(source.read_text(), commit)
            directory.mkdir()
            if source.name == "p10k":
                (directory / "gitstatus").mkdir()
            leaf = "zinit.zsh" if source.name == "zinit" else "powerlevel10k.zsh-theme"
            (directory / leaf).write_text(commit)

        app.checkout = checkout
        app.HOME, app.MISE, app.ZINIT = home, home / ".local/share/mise", home / ".local/share/zinit"
        runtimes = app.prepare(raw, stage, roles)
        app.publish(raw, stage, runtimes, os.getuid(), os.getgid(), roles)
        tools = {"mise", "bun", "bunx", "uv", "uvx", "lightpanda"} | ({"rtk", "opencode"} & roles)
        self.assertEqual({p.name for p in (home / ".local/bin").iterdir()}, tools)
        self.assertTrue((app.MISE / "shims/node").is_file())
        self.assertTrue((home / ".config/mise/config.toml").is_file())
        slug = reproduce.TARGETS["target"](distro)["slug"]
        notes = home / f".local/share/doc/{slug}-apps"
        self.assertEqual(app.digest(notes / app.LIGHTPANDA_SOURCE), app.LIGHTPANDA_SOURCE_SHA256)
        self.assertEqual(app.digest(notes / "lightpanda.txt"), app.LIGHTPANDA_LICENSE_SHA256)
        self.assertEqual({p.stem for p in notes.glob("*.txt")}, roles - {"licenses"})
        for path in (".paseo", ".config/systemd", ".config/magpie", ".local/share/magpie",
                     ".local/share/pnpm", ".local/lib/dsh", ".local/share/paseo-plugins"):
            self.assertFalse((home / path).exists(), path)


def fixture(path, role):
    node = f"node-v{builder.app.NODE}-linux-x64"
    members = {
        "node": [f"{node}/{leaf}" for leaf in ("bin/node", "bin/npm", "bin/npx", "LICENSE")],
        "uv": ["uv", "uvx"], "rtk": ["rtk", "LICENSE", "LICENSE-ENGINE"],
        "gitstatusd": ["gitstatusd-linux-x86_64"], "pnpm": ["pnpm"], "opencode": ["opencode"],
    }
    if role == "bun":
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("bun-linux-x64-baseline/bun", b"fixture")
    elif role in members:
        with tarfile.open(path, "w:xz" if role == "node" else "w:gz") as archive:
            for leaf in members[role]:
                entry = tarfile.TarInfo(leaf)
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b"x"))
    else:
        path.write_text(path.name)


if __name__ == "__main__":
    unittest.main()
