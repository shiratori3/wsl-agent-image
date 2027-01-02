"""只在临时目录生成合成 Core，用内存签核和传输替身验证匿名消费边界。"""

from copy import deepcopy
import fcntl
import io
import json
import os
from pathlib import Path
import runpy
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_image
from test_public_seed_history import synthetic_review
from test_public_seed_registry import Response, token


ROOT = Path(__file__).resolve().parents[1]
PUBLIC = runpy.run_path(str(ROOT / "lib/public_seed.py"))
SHA = PUBLIC["OCI"]["sha"]
PIN = PUBLIC["PLAN"]["digest"]
NAME = PUBLIC["NAME"]


def synthetic_core(work):
    image = SimpleNamespace(**runpy.run_path(str(ROOT / "image.py"),
                                            init_globals={"DISTRO": "debian-13", "PROFILE": "core"}))
    fixture = test_image.ImageTests()
    fixture.base = work
    fixture.fixture(image)
    fixture.put("etc/group", "root:x:0:\nagent:x:1000:\nsudo:x:27:\ndocker:x:998:\nshadow:x:42:\n")
    fixture.put("etc/gshadow", "".join(f"{g}:!::\n" for g in ("root", "agent", "sudo", "docker", "shadow")))
    fixture.put("var/lib/dpkg/status", "".join(
        f"Package: {n}\nStatus: install ok installed\nVersion: {v}\nArchitecture: {arch}\n\n"
        for n, v, arch, *_ in (row.split() for row in (ROOT / "lib/system.lock").read_text().splitlines())))

    def metadata(item):
        name = item.name.removeprefix("./")
        item.uname = item.gname = ""
        item.uid = item.gid = 1000 if name.startswith("home/agent/") else 0
        if item.isdir():
            item.mode = 0o755
        elif name in ("etc/shadow", "etc/gshadow"):
            item.gid, item.mode = 42, 0o640
        elif name in ("etc/passwd", "etc/group", "var/lib/dpkg/status"):
            item.mode = 0o644
        return item

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        archive.add(fixture.root, arcname=".", filter=metadata)
    return stream.getvalue()


class PublicSeedTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="public-seed.")))
        self.reviews = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="public-review.")))
        self.out = self.work / "out"
        self.registry = Mock()
        self.client = Mock(return_value=self.registry)
        self.enterContext(patch.dict(PUBLIC["WIRE"], PublicRegistry=self.client))
        self.setup_release(b"fixture")

    def setup_release(self, data, result=None):
        result = result or PUBLIC["BUILD"]["result"]("core", "1" * 64, "4" * 64, "2" * 64)
        self.raw = PUBLIC["manifest"]("a" * 40, result, len(data), SHA(data))
        self.record = dict(format="wsl-agent-public-seed-release-v2", source=PUBLIC["SOURCE"], seed_sha256=SHA(data),
                           package=PUBLIC["PACKAGE"], revision="a" * 40, result=result, size=len(data),
                           digest="sha256:" + SHA(self.raw))
        self.review = synthetic_review(self.reviews, self.record, self.raw, SHA)
        self.registry.manifest.return_value = self.raw

        def download(digest, size, dest):
            dest.touch(mode=0o600, exist_ok=False)
            dest.write_bytes(data)

        self.registry.download.side_effect = download

    def fetch(self, record=None, out=None, *, pin=None):
        record = record or self.record
        with patch.dict(PUBLIC["fetch"].__globals__, APPROVED_RELEASES=(record,), REVIEWS={PIN(record): self.review}):
            return PUBLIC["fetch"](pin or PIN(record), out or self.out)

    def test_synthetic_locked_archive_and_only_one_layer(self):
        # 常规 discover 未开启隔离模式，另起解释器，不能跳过正式 archive 的身份检查。
        if not sys.flags.isolated:
            subprocess.run([sys.executable, "-IBS", "-c",
                            "import sys, unittest; sys.path.insert(0, 'tests'); unittest.main(module=None)",
                            "test_public_seed.PublicSeedTests." + self._testMethodName],
                           cwd=ROOT, check=True, stdin=subprocess.DEVNULL,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.work)})
            return
        original = synthetic_core(self.work)
        source = self.work / "formal"
        source.mkdir()
        (source / "core.tar.gz").write_bytes(original)
        result = PUBLIC["BUILD"]["result"]("core", "1" * 64, SHA(original), "2" * 64)
        (source / "mkosi-result.json").write_bytes(PUBLIC["PLAN"]["encode"](result))
        for path in source.iterdir():
            path.chmod(0o600)
        # 合成制品只替换 chezmoi、Lightpanda 的期望摘要，不跳过归档、权限与系统锁核验。
        load = runpy.run_path

        def fixture_locks(path, *args, **kwargs):
            module = load(path, *args, **kwargs)
            if Path(path) == ROOT / "image.py":
                files = module["CHEZ_FILES"]
                files.update({name: (SHA(b"fixture\n"), mode) for name, (_, mode) in files.items()})
                files = module["LIGHTPANDA_FILES"]
                files.update(dict.fromkeys(files, SHA(b"fixture\n")))
            elif Path(path) == ROOT / "lib/public_seed.py":
                module["approved"].__globals__["APPROVED_RELEASES"] = (self.record,)
                module["approved"].__globals__["REVIEWS"] = {PIN(self.record): self.review}
            elif Path(path) == ROOT / "lib/archive_apps.py":
                module["prepare"] = prepare
            return module

        def prepare(cache, inputs, distro, profile, *, runtime):
            # 只替代外部应用缓存的解析；从合成文件树读取，不解包，也不执行其中的程序。
            self.assertEqual((cache, distro, profile, runtime), (self.work / "cache", "debian-13", "core", None))
            entries = {}
            for name in required:
                path = self.work / "rootfs" / name
                owner = 1000 if name.startswith(image["AGENT"]) else 0
                link = os.readlink(path) if path.is_symlink() else None
                mode = stat.S_IMODE(path.lstat().st_mode)
                entries[name] = (None if link else path, mode, owner, link)
            return entries

        projected = self.work / "projected"
        with patch.object(runpy, "run_path", fixture_locks):
            PUBLIC["PROJECTION"]["project"](source, PIN(result), projected)
        data = (projected / NAME).read_bytes()
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            names = {member.name.removeprefix("./") for member in archive}
            self.assertTrue(PUBLIC["PROJECTION"]["notices"]().keys() <= names)
            image = fixture_locks(str(ROOT / "image.py"), init_globals={"DISTRO": "debian-13", "PROFILE": "core"})
            self.assertTrue(names.isdisjoint(image["LIGHTPANDA_FILES"]))
            for leaf in ("bun", "bunx", "gitstatusd", "lightpanda", "chezmoi", "node", "pnpm"):
                self.assertFalse(any(name.endswith("/" + leaf) and not archive.getmember("./" + name).isdir()
                                     for name in names), leaf)
        self.setup_release(data, result)
        # 再走一次真实传输模块，只在 HTTPS 连接处替换响应，不读取网络或令牌。
        responses = iter((token(), Response(self.raw), token(), Response(data)))
        with patch.object(runpy, "run_path", fixture_locks), \
                patch.dict(PUBLIC["WIRE"], PublicRegistry=runpy.run_path(
                    str(ROOT / "lib/public_seed_registry.py"))["PublicRegistry"]), \
                patch("http.client.HTTPSConnection") as connection:
            connection.return_value.getresponse.side_effect = responses
            self.assertEqual(self.fetch(), SHA(data))
        requests = connection.return_value.request.call_args_list
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[1].args, ("GET", f"/v2/{PUBLIC['PACKAGE']}/manifests/{self.record['digest']}"))
        self.assertEqual(requests[3].args, ("GET", f"/v2/{PUBLIC['PACKAGE']}/blobs/sha256:{SHA(data)}"))
        self.assertEqual(os.listdir(self.out), [NAME])
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.out / NAME).stat().st_mode), 0o600)
        self.assertEqual((self.out / NAME).read_bytes(), data)
        doc = json.loads(self.raw)
        self.assertEqual(len(doc["layers"]), 1)
        self.assertEqual(doc["layers"][0]["annotations"]["org.opencontainers.image.title"], NAME)
        self.assertNotIn(b"system.tar.gz", self.raw)

        required = {*image["TEAM_FILES"], *image["CHEZ_FILES"], *image["OPTIONAL_FILES"],
                    *(n for n in image["LEAN_FILES"] if n.startswith(image["AGENT"])),
                    image["NODE_HOME"] + "bin/node"}
        args = SimpleNamespace(distro="debian-13", profile="core", seed=self.out / NAME, seed_sha256=None,
                               public_release_sha256=PIN(self.record), cache=self.work / "cache",
                               output=self.work / "delivery", runtime=None, runtime_sha256=None)
        args.cache.mkdir(mode=0o700)
        with patch.object(runpy, "run_path", fixture_locks), patch("socket.socket", side_effect=AssertionError):
            image["archive"](args)
            self.assertEqual(args.seed.read_bytes(), data)
            self.assertEqual(os.listdir(args.cache), [])
            with tarfile.open(args.output / image["SPEC"]["archive"]) as final:
                seen = set()
                for member in final:
                    name = member.name.removeprefix("./")
                    if name in image["LIGHTPANDA_FILES"]:
                        seen.add(name)
                        self.assertEqual((member.uid, member.gid, member.mode),
                                         (1000, 1000, 0o755 if name in image["EXECUTABLES"] else 0o644))
                self.assertEqual(len(seen), 3)
                self.assertEqual(seen, image["LIGHTPANDA_FILES"].keys())
            for name in image["LIGHTPANDA_FILES"]:
                with self.subTest(file=name):
                    path = self.work / "rootfs" / name
                    mode = stat.S_IMODE(path.stat().st_mode)
                    path.chmod(mode | 0o020)
                    args.output = self.work / "rejected"
                    with self.assertRaisesRegex(ValueError, "Lightpanda"):
                        image["archive"](args)
                    self.assertFalse(args.output.exists())
                    path.chmod(mode)
        self.assertFalse(list(self.work.glob(".archive-*")))

    def test_archive_rejects_root_mixed_identity_and_conflicting_pins(self):
        backend = PUBLIC["OCI"]["BACKEND"]
        with patch("os.getuid", return_value=0), patch("os.geteuid", return_value=0):
            with self.assertRaisesRegex(ValueError, "普通用户"):
                backend["require_user"]()
            with self.assertRaises(ValueError):
                PUBLIC["PLAN"]["ordinary_user"]()
        with patch("os.geteuid", return_value=os.getuid() + 1), self.assertRaisesRegex(ValueError, "普通用户"):
            backend["require_user"]()
        result = subprocess.run([sys.executable, "-IBS", ROOT / "image.py", "archive", "--distro", "debian-13",
                                 "--profile", "core", "--seed", self.work / NAME, "--cache", self.work,
                                 "--output", self.out, "--seed-sha256", self.record["seed_sha256"],
                                 "--public-release-sha256", PIN(self.record)], stdin=subprocess.DEVNULL,
                                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"not allowed with argument", result.stderr)
        self.assertFalse(self.out.exists())

    def test_complete_core_not_accepted_as_seed(self):
        self.setup_release(synthetic_core(self.work))
        with self.assertRaisesRegex(ValueError, "夹带延后项"):
            self.fetch()
        self.assertFalse(self.out.exists())

    def test_docker_projection_and_registered_download(self):
        projection = PUBLIC["PROJECTION"]
        core = self.work / "debian13-agent.tar.gz"
        data = synthetic_core(self.work)
        core.write_bytes(data)
        core.chmod(0o600)
        load = runpy.run_path

        def fixture(path, *args, **kwargs):
            module = load(path, *args, **kwargs)
            if Path(path) == ROOT / "image.py":
                files = module["CHEZ_FILES"]
                files.update({k: (SHA(b"fixture\n"), mode) for k, (_, mode) in files.items()})
                files = module["LIGHTPANDA_FILES"]
                files.update(dict.fromkeys(files, SHA(b"fixture\n")))
            return module

        projected = self.work / "projected"
        with patch.object(runpy, "run_path", fixture), patch("socket.socket", side_effect=AssertionError):
            projection["project_docker"](core, SHA(data), projected)
        self.assertEqual(core.read_bytes(), data)
        self.assertEqual(os.listdir(projected), [NAME])
        seed = (projected / NAME).read_bytes()
        self.setup_release(seed, projection["docker_result"](SHA(data)))
        self.assertEqual(self.fetch(), SHA(seed))
        self.assertEqual((self.out / NAME).read_bytes(), seed)

        # 每个反例都给出改动后的真实摘要，不能只靠哈希不符拒绝。
        for name, value, mode, owner in (
            ("etc/machine-id", b"used", 0o644, 0),
            ("etc/debian13-agent-initialized", b"yes", 0o600, 0),
            ("etc/debian13-agent-image", b"ubuntu2404-agent-v1-core\n", 0o644, 0),
            ("etc/passwd", b"root:x:0:0:root:/root:/bin/bash\n", 0o644, 1000),
            ("var/lib/dpkg/status", b"bad", 0o644, 0),
            ("home/agent/.zshrc", b"changed", 0o644, 1000),
            ("home/agent/.local/bin/lightpanda", b"changed", 0o755, 1000),
        ):
            dest = self.work / "bad"
            dest.mkdir(exist_ok=True)
            bad = dest / core.name
            projection["TREE"]["rewrite"](core, bad, {name: (value, mode, owner, None)}, {name})
            bad.chmod(0o600)
            with self.subTest(name=name), patch.object(runpy, "run_path", fixture), \
                    self.assertRaises(ValueError):
                projection["project_docker"](bad, SHA(bad.read_bytes()), self.work / "rejected")
            self.assertFalse((self.work / "rejected").exists())
            bad.unlink()

    def test_projection_requires_matching_trust_pair(self):
        core = self.work / "debian13-agent.tar.gz"
        core.write_bytes(b"fixture")
        core.chmod(0o600)
        project = PUBLIC["PROJECTION"]["project_docker"]
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            project(core, "1" * 64, self.out)
        for path in (Path(core.name), self.work / "core.tar.gz", self.work / NAME):
            with self.assertRaisesRegex(ValueError, "原名"):
                project(path, SHA(b"fixture"), self.out)
        for options in (["--core", core], ["--core", core, "--result-sha256", "1" * 64],
                        ["--source", self.work, "--core-sha256", "2" * 64],
                        ["--source", self.work, "--core", core, "--core-sha256", "2" * 64]):
            result = subprocess.run([sys.executable, "-IBS", ROOT / "lib/public_projection.py", "project",
                                     *options, "--output", self.out], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.out.exists())

    def test_docker_projection_binds_shared_validators(self):
        projection = PUBLIC["PROJECTION"]
        plan = projection["PLAN"]
        original = plan["source_hashes"]
        expected = projection["recipe"]("docker-locked")
        for path in ("lib/mkosi_build.py", "lib/native_plan.py"):
            def changed(files):
                hashes = original(files)
                if path in hashes:
                    hashes[path] = SHA(b"changed")
                return hashes

            with self.subTest(path=path), patch.dict(plan, source_hashes=changed):
                self.assertNotEqual(expected, projection["recipe"]("docker-locked"))

    def test_backend_and_recipe_cannot_be_exchanged(self):
        old, old_raw = self.record, self.raw
        projection = PUBLIC["PROJECTION"]
        docker = projection["docker_result"](old["result"]["archive_sha256"])
        self.setup_release(b"fixture", docker)
        for raw, record, backend in ((old_raw, old, "mkosi-v26"), (self.raw, self.record, "docker-locked")):
            annotations = json.loads(raw)["annotations"]
            self.assertEqual(annotations["io.wsl-agent.backend"], backend)
            self.assertEqual(annotations["io.wsl-agent.recipe"], record["result"]["recipe"])
            self.assertEqual(annotations["io.wsl-agent.result"], PIN(record["result"]))
            self.assertEqual(annotations["io.wsl-agent.projection"], projection["recipe"](backend))
        self.assertNotEqual(projection["recipe"](), projection["recipe"]("docker-locked"))
        for key, value in (("backend", "mkosi-v26"), ("format", "wsl-agent-mkosi-result-v1"),
                           ("system_lock_sha256", "b" * 64), ("recipe", old["result"]["recipe"]),
                           ("stage", "baseline"), ("archive_sha256", "a" * 64),
                           ("distro", "ubuntu-24.04"), ("job_sha256", "c" * 64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fetch({**self.record, "result": {**docker, key: value}})
        with self.assertRaises(ValueError):
            self.fetch({**old, "result": docker})
        self.client.assert_not_called()
        self.registry.manifest.return_value = old_raw
        with self.assertRaises(ValueError):
            self.fetch()
        self.registry.download.assert_not_called()

    def test_prefetch_rejects_busy_cache_and_unsafe_files_before_download(self):
        cache = self.work / "cache"
        cache.mkdir(mode=0o700)
        apps = cache / "apps"
        apps.mkdir(mode=0o700)
        inputs = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
        bundle = cache / next(iter(inputs["bundles"]()))
        prefetch = PUBLIC["PROJECTION"]["prefetch"]
        with patch("subprocess.Popen", side_effect=AssertionError):
            with PUBLIC["PLAN"]["directory"](cache) as fd:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    prefetch(cache)
            bundle.symlink_to(ROOT / "LICENSE")
            with self.assertRaises(ValueError):
                prefetch(cache)
            bundle.unlink()
            bundle.mkdir()
            with self.assertRaises(ValueError):
                prefetch(cache)
            bundle.rmdir()
            os.mkfifo(cache / next(iter(inputs["inventory"]("core"))))
            with self.assertRaises(ValueError):
                prefetch(cache)

    def test_assembly_requires_debian_and_exact_registered_size(self):
        backend = PUBLIC["OCI"]["BACKEND"]
        seed = self.work / NAME
        seed.write_bytes(b"fixture-extra")
        with self.assertRaisesRegex(ValueError, "大小"):
            backend["snapshot"](seed, SHA(b"fixture"), self.out, size=7)
        self.assertFalse(self.out.exists())
        args = SimpleNamespace(seed=seed, public_release_sha256=PIN(self.record), seed_sha256=None,
                               cache=self.work / "cache", output=self.out, runtime=None, runtime_sha256=None)
        args.cache.mkdir()
        for distro in ("debian-13", "ubuntu-24.04"):
            for profile in ("core", "agent", "full"):
                args.distro, args.profile = distro, profile
                image = runpy.run_path(str(ROOT / "image.py"), init_globals={"DISTRO": distro, "PROFILE": profile})
                with patch.dict(backend["check_invocation"].__globals__, require_user=Mock()):
                    if distro != "debian-13" or profile == "full":
                        with self.assertRaisesRegex(ValueError, "Debian 13" if distro != "debian-13" else "runtime"):
                            backend["assemble"](args, image)
                    else:
                        with self.assertRaisesRegex(ValueError, "未登记"):
                            backend["assemble"](args, image)
        self.assertFalse(self.out.exists())

    def test_first_public_release_review(self):
        pin = "8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf"
        record, raw = PUBLIC["approved"](pin)
        evidence = (ROOT / "docs/maintainers/audit/debian-core-b86471a.json").read_bytes()
        review = json.loads(evidence)
        self.assertEqual(SHA(evidence), record["review_sha256"])
        self.assertEqual(review["record"], {k: v for k, v in record.items() if k != "review_sha256"})
        self.assertEqual(review["projection_sha256"], json.loads(raw)["annotations"]["io.wsl-agent.projection"])
        notices = PUBLIC["PROJECTION"]["notices"]()
        self.assertEqual(review["docker_notices_sha256"], {k: SHA(v) for k, v in notices.items()})
        for name in ("PUBLIC-CORE.md", "audit/debian-core.md"):
            text = (ROOT / "docs/maintainers" / name).read_text()
            self.assertIn(pin, text)
            self.assertIn(review["sources"]["release"], text)

    def test_artifact_inputs_bind_generation_not_consumption(self):
        plan = PUBLIC["PROJECTION"]["PLAN"]
        original = plan["source_hashes"]
        expected = PUBLIC["approved"](PUBLIC["HISTORICAL_RELEASE"])
        result = PUBLIC["PROJECTION"]["docker_result"]("4" * 64)
        for name in ("lib/reproduce.sh", "lib/system-cache.sh"):
            def changed(files):
                hashes = original(files)
                if name in hashes:
                    hashes[name] = SHA(b"changed")
                return hashes

            with self.subTest(name=name), patch.dict(plan, source_hashes=changed):
                self.assertEqual(PUBLIC["approved"](PUBLIC["HISTORICAL_RELEASE"]), expected)
                with self.assertRaisesRegex(ValueError, "本地配方"):
                    PUBLIC["manifest"]("a" * 40, result, 123, "5" * 64)

        def delivery_changed(files):
            hashes = original(files)
            for name in ("lib/delivery_docs.py", "lib/upgrade_payload.py"):
                if name in hashes:
                    hashes[name] = SHA(b"changed")
            return hashes

        with patch.dict(plan, source_hashes=delivery_changed):
            self.assertEqual(PUBLIC["PROJECTION"]["docker_result"]("4" * 64), result)

    def test_unapproved_and_external_pin(self):
        with self.assertRaises(ValueError):
            PUBLIC["fetch"](PIN(self.record), self.out)
        for value in ("latest", "A" * 64, "0" * 64, self.record["digest"], self.record["result"]["archive_sha256"]):
            with self.assertRaises(ValueError):
                self.fetch(pin=value)
        self.client.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_record_identity_and_formal_recipe(self):
        for key, value in (("source", "fork/repo"), ("package", "owner/other"), ("revision", "b" * 40),
                           ("review_sha256", "true"), ("seed_sha256", "4" * 64),
                           ("size", True), ("size", 2**31 + 1),
                           ("format", "wsl-agent-kvm-core-trial-v1"), ("approved", True), ("digest", "latest")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fetch({**self.record, key: value})
        for key, value in (("format", "wsl-agent-kvm-core-trial-v1"), ("stage", "baseline"),
                           ("approved", False), ("publish", False), ("distro", "ubuntu-24.04"),
                           ("recipe", "f" * 64), ("runtime_sha256", "a" * 64),
                           ("job_sha256", "b" * 64), ("archive_sha256", "c" * 64)):
            changed = deepcopy(self.record)
            changed["result"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fetch(changed)
        self.client.assert_not_called()

    def test_remote_cannot_choose_content(self):
        for mutate in (
            lambda d: d["layers"].append(d["layers"][0]),
            lambda d: d["layers"].clear(),
            lambda d: d["layers"][0].update(urls=["https://invalid.invalid/"]),
            lambda d: d["layers"][0]["annotations"].update({"org.opencontainers.image.title": "../escape"}),
            lambda d: d["config"].update(data="unexpected"),
            lambda d: d["annotations"].update({"io.wsl-agent.target": "ubuntu-24.04/amd64/core"}),
            lambda d: d["annotations"].update({"io.wsl-agent.source": "fork/repo"}),
        ):
            doc = json.loads(self.raw)
            mutate(doc)
            raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
            self.registry.manifest.return_value = raw
            with self.assertRaises(ValueError):
                self.fetch()
            with self.assertRaises(ValueError):
                self.fetch({**self.record, "digest": "sha256:" + SHA(raw)})
        self.registry.manifest.return_value = self.raw.replace(b'"schemaVersion":2', b'"schemaVersion":1,"schemaVersion":2')
        with self.assertRaises(ValueError):
            self.fetch()
        self.registry.download.assert_not_called()
        self.assertEqual(os.listdir(self.work), [])

    def test_reject_nonarchive_tampering_and_interruption(self):
        with self.assertRaises((OSError, tarfile.TarError, ValueError)):
            self.fetch()
        original = self.registry.download.side_effect
        for fault in ("wrong", "extra", "mode", "interrupt", "link"):
            def download(digest, size, dest):
                original(digest, size, dest)
                if fault == "wrong":
                    dest.write_bytes(b"changed")
                elif fault == "extra":
                    (dest.parent / "extra").touch()
                elif fault == "mode":
                    dest.chmod(0o644)
                elif fault == "link":
                    dest.unlink()
                    dest.symlink_to(ROOT / "LICENSE")
                else:
                    raise InterruptedError

            self.registry.download.side_effect = download
            with self.subTest(fault=fault), self.assertRaises((ValueError, InterruptedError)):
                self.fetch()
            self.assertEqual(os.listdir(self.work), [])

    def test_output_guards(self):
        self.out.mkdir()
        alias = self.work / "alias"
        alias.symlink_to(self.work)
        unsafe = self.work / "unsafe"
        unsafe.mkdir()
        unsafe.chmod(0o755)
        for out in (Path("relative"), self.out, alias / "escape", unsafe / "dest", self.work / ".." / "bad"):
            with self.assertRaises(ValueError):
                self.fetch(out=out)
        self.client.assert_not_called()

    def test_sigterm_removes_partial_download_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGTERM)

        def interrupt(digest, size, dest):
            dest.write_bytes(b"partial")
            handler = signal.getsignal(signal.SIGTERM)
            self.assertTrue(callable(handler) and handler is not previous)
            signal.raise_signal(signal.SIGTERM)

        self.registry.download.side_effect = interrupt
        with self.assertRaises(InterruptedError):
            self.fetch()
        self.assertIs(signal.getsignal(signal.SIGTERM), previous)
        self.assertEqual(os.listdir(self.work), [])

    def test_parent_swap_does_not_redirect_staging_or_overwrite(self):
        parent = self.work / "private"
        parent.mkdir(mode=0o700)
        original = self.work / "original"
        write = self.registry.download.side_effect

        def swap(digest, size, dest):
            parent.rename(original)
            parent.mkdir(mode=0o700)
            (parent / "out").write_bytes(b"existing")
            write(digest, size, dest)

        self.registry.download.side_effect = swap
        with patch.dict(PUBLIC["PROJECTION"], verify=Mock()), self.assertRaises(ValueError):
            self.fetch(out=parent / "out")
        self.assertEqual(os.listdir(original), [])
        self.assertEqual(os.listdir(parent), ["out"])
        self.assertEqual((parent / "out").read_bytes(), b"existing")

    def test_cli_denies_unknown_inputs_without_prompt(self):
        for extra in ([], ["--token-stdin"], ["--registry", "secret"], ["--token", "secret"]):
            result = subprocess.run([sys.executable, "-IBS", ROOT / "scripts/pull_public_core.py", "--release-sha256",
                                     PIN(self.record), "--output", self.out, *extra], env={"PATH": "/usr/bin:/bin"},
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertNotIn(b"secret", result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)
            self.assertFalse(self.out.exists())
