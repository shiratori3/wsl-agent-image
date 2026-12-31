import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("app_inputs", PROJECT / "lib/app_inputs.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
app = builder.app


class InputsTest(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        context = tempfile.TemporaryDirectory(dir=tmp, prefix="app-inputs-")
        self.addCleanup(context.cleanup)
        self.root = Path(context.name)
        self.inputs = self.root / "inputs"
        self.cache = self.root / "cache"
        self.inputs.mkdir()
        self.cache.mkdir()

    def test_locks(self):
        for name, (package, version, *_) in builder.NPM.items():
            directory = builder.LOCKS / name
            builder._check_lock(directory, package, version)
            lock = json.loads((directory / "package-lock.json").read_bytes())
            self.assertEqual(set(json.loads((directory / "package.json").read_bytes())),
                             {"name", "private", "dependencies"})
            if name == "paseo":
                packages = lock["packages"]
                for module in ("cli", "client", "highlight", "plugin", "protocol", "relay", "server"):
                    scoped = f"@getpaseo/{module}"
                    item = packages[f"node_modules/{scoped}"]
                    self.assertEqual(item["version"], version, scoped)
                    self.assertEqual(item["resolved"], f"https://registry.npmjs.org/{scoped}/-/{module}-{version}.tgz")
                client = packages["node_modules/@opencode/client"]
                self.assertEqual(client["version"], app.OPENCODE_CLIENT)
                self.assertEqual(client["integrity"], app.NPM_INTEGRITY["@opencode/client"])

    def test_magpie_cli_release(self):
        self.assertEqual(builder.NAMES["magpie"], f"magpie-v{app.MAGPIE_VERSION}-cli-linux-amd64")
        self.assertEqual(builder.URLS["magpie"],
                         f"https://github.com/yetone/magpie/releases/download/v{app.MAGPIE_VERSION}/magpie-cli-linux-amd64")

    def test_incomplete_lock_never_runs_npm(self):
        source = builder.LOCKS / "paseo"
        target = self.root / "paseo"
        target.mkdir()
        (target / "package.json").write_bytes((source / "package.json").read_bytes())
        lock = json.loads((source / "package-lock.json").read_bytes())
        del lock["packages"]["node_modules/node-pty"]["integrity"]
        (target / "package-lock.json").write_text(json.dumps(lock))
        with patch.object(builder, "LOCKS", self.root), patch.object(builder, "_run") as run:
            with self.assertRaisesRegex(ValueError, "node-pty"):
                builder._npm(self.root, self.inputs, self.cache, {}, self.root / "unused")
            run.assert_not_called()

    def test_bundle_from_repository_and_cache(self):
        env = dict(PATH="/usr/bin:/bin", HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1",
                   GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_GLOBAL="/dev/null")

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, env=env, text=True).strip()

        git("init", "-q", "-b", "main")
        for message in ("base", "pin", "later"):
            git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-q", "--allow-empty", "-m", message)
        commit = git("rev-parse", "HEAD~1")
        for i, source in enumerate((self.root, self.root / "missing")):
            work = self.root / str(i)
            work.mkdir()
            output = work / "test.bundle"
            builder._bundle(work, self.cache, output, env, source, commit)
            self.assertEqual(git("bundle", "list-heads", output), f"{commit} refs/heads/image-pin")
            self.assertEqual(git("-C", work / f"{commit}.git", "rev-list", "--count", commit), "2")

    def test_build(self):
        self.assertEqual(set(builder.URLS), set(app.UPSTREAM_SHA256))
        self.assertEqual(len(app.FILES), 18)
        self.assertEqual(builder.URLS["lightpanda"],
                         "https://github.com/lightpanda-io/browser/releases/download/1.0.11/lightpanda-x86_64-linux")
        calls = []
        npm = []
        source = self.root / builder.BETTER_SOURCE
        source.mkdir()
        package = {"name": "better-paseo", "version": "1.12.0", "license": "MIT", "dependencies": {}}
        (source / "package.json").write_text(json.dumps(package))
        (source / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {"": package}}))
        (source / "paseo-plugin.json").write_text(json.dumps({
            "id": "better-paseo", "requirements": {"paseo": ">=0.20.0"}, "build": builder.BETTER_BUILD,
        }))
        archive_path = self.cache / (source.name + ".tar.gz")
        with tarfile.open(archive_path, "w:gz") as out:
            out.add(source, arcname=source.name)

        def obtain(cache, name, url, digest):
            self.assertEqual(cache, self.cache)
            self.assertEqual(Path(name).name, name)
            self.assertTrue(url.startswith("https://"))
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            calls.append((name, url, digest))
            path = cache / name
            if path != archive_path:
                path.write_text(name)
            else:
                self.assertEqual(url, builder.BETTER_URL)
                self.assertEqual(digest, app.digest(path))
            return path

        def run(cwd, env, command, *args):
            self.assertNotIn("NPM_CONFIG_USERCONFIG", env)
            if cwd.name == "checkout":
                self.assertEqual(cwd.parent.parent.parts[-2:], ("plugins", ".staging"))
                if command == "npm":
                    self.assertEqual(args, ("ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"))
                    self.assertEqual(env["npm_config_registry"], "https://registry.npmjs.org")
                    npm.append("better-paseo")
                else:
                    self.assertEqual((command, *args), ("node", "scripts/build-client.mjs", "--install"))
                    self.assertNotIn("http_proxy", env)
                    self.assertNotIn("npm_config_cache", env)
                    for leaf in ("index.client.ts", "index.server.ts", "LICENSE", "THIRD-PARTY-NOTICES.txt",
                                 "server/tasks-chunk.ts", "server/highlight-worker-source.ts",
                                 "server/highlight-dependencies.ts", "server/locale-packs.ts"):
                        (cwd / leaf).parent.mkdir(exist_ok=True)
                        (cwd / leaf).write_bytes(b"fixture")
                    self.enterContext(patch.object(app, "BETTER_PASEO_TREE", app.better_paseo_digest(cwd)))
                return
            self.assertEqual(env["http_proxy"], "")
            if command == "tar":
                sdk = cwd / args[1].name.removesuffix(".tar.xz")
                sdk.mkdir()
                (sdk / "bin").mkdir()
                (sdk / "bin/node").write_bytes(b"fixture")
                (sdk / "LICENSE").write_text(sdk.name)
            elif command == "npm":
                self.assertEqual(args[0], "ci")
                self.assertIn("--omit=dev", args)
                self.assertIn(builder.NPM[cwd.name][3], env["PATH"])
                self.assertEqual(env["npm_config_python"], "/usr/local/bin/python3.13")
                self.assertEqual(env["PATH"].split(":")[1], "/usr/local/bin")
                npm.append(cwd.name)
                leaf = ("@getpaseo/server/dist/server/web-ui/index.html" if cwd.name == "paseo"
                        else "@deepseek-ai/dsh/LICENSE")
                file = cwd / "node_modules" / leaf
                file.parent.mkdir(parents=True)
                file.write_bytes(b"fixture")
            else:
                self.assertEqual(command, "node")

        def bundle(work, cache, output, env, url, commit):
            self.assertIn(commit, app.COMMITS.values())
            output.write_text(commit)

        with patch.dict(os.environ, {"http_proxy": "", "NPM_CONFIG_USERCONFIG": "/personal"}), \
                patch.object(sys, "executable", "/usr/local/bin/python3.13"), \
                patch.object(builder, "_run", run), patch.object(builder, "_bundle", bundle), \
                patch.object(builder, "BETTER_SHA256", app.digest(archive_path)), \
                patch.object(builder, "DSH_LICENSE_SHA256", hashlib.sha256(b"fixture").hexdigest()):
            builder.build(self.inputs, self.cache, obtain)
            builder.compile_plugin(self.root / "better-paseo")
            self.assertFalse((self.inputs / "SHA256SUMS").exists())
            builder.finish(self.inputs)
        self.assertEqual(npm, ["paseo", "better-paseo", "dsh"])
        self.assertEqual(len(calls), len(set(name for name, _, _ in calls)))
        self.assertEqual({p.name for p in self.inputs.iterdir()}, set(app.FILES) | {"SHA256SUMS"})
        lines = (self.inputs / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(lines, [f"{app.digest(self.inputs / n)}  {n}" for n in sorted(app.FILES)])
        for name, role in app.FILES.items():
            if role in app.UPSTREAM_SHA256:
                self.assertIn((name, builder.URLS[role], app.UPSTREAM_SHA256[role]), calls)
        with tarfile.open(self.inputs / "licenses.tar.gz") as archive:
            self.assertEqual(set(archive.getnames()), {f"{r}.txt" for r in app.LICENSE_ROLES} | set(builder.SOURCES))
            self.assertEqual(archive.extractfile("dsh.txt").read(), b"fixture")
            self.assertEqual(archive.extractfile("uv.txt").read().count(b"license-"), 2)
        with tarfile.open(self.inputs / "magpie-models.tar.gz") as archive:
            self.assertEqual({p.name for p in archive if p.isfile()}, set(app.MODEL_SHA256))
        with tarfile.open(self.inputs / "npm-apps.tar.gz") as archive:
            self.assertEqual({p.split("/")[0] for p in archive.getnames()}, set(builder.NPM))

    def test_download_failure(self):
        def fail(*args):
            raise ValueError("SHA256")

        with self.assertRaisesRegex(ValueError, "SHA256"):
            builder.build(self.inputs, self.cache, fail)
        self.assertEqual(list(self.inputs.iterdir()), [])

    def test_plugin_source_and_build_fail_closed(self):
        source = self.root / "source"
        source.write_bytes(b"unexpected")
        with patch.object(builder, "_run") as run:
            with self.assertRaisesRegex(ValueError, "源码摘要"):
                builder._prepare_better_paseo(self.root, self.root / "plugin-stage", source, self.root, {})
            run.assert_not_called()
        checkout = self.root / "better-paseo/plugins/.staging/test/checkout"
        checkout.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "paseo-plugin.json"):
            builder.finish(self.inputs)
        self.assertEqual(list(self.inputs.iterdir()), [])
