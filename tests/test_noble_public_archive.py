"""从合成锁定 Noble Core 经实际投影与 archive CLI 到三个静态交付包。"""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import noble_apt_fixture
import test_image


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "lib"
DISTRO = "ubuntu-24.04"
NAME = "ubuntu2404-public-seed.tar.gz"
PIN = "--public-seed-sha256"
LOAD = runpy.run_path
ESBUILD = "paseo/node_modules/@esbuild/linux-x64/bin/esbuild"
CLI = "paseo/node_modules/esbuild/bin/esbuild"
NATIVE = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00napi_register_module_v1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def synthetic_core(fixture, projection):
    noble_apt_fixture.add_apt(fixture, projection)
    image = fixture.image
    audit = projection["AUDIT"]
    rows = [row.split() for row in image.TARGETS["system_lock"](DISTRO)]
    fixture.put("etc/group", "root:x:0:\nagent:x:1000:\nsudo:x:27:\ndocker:x:998:\nshadow:x:42:\n")
    fixture.put("etc/gshadow", "".join(f"{g}:!::\n" for g in ("root", "agent", "sudo", "docker", "shadow")))
    fixture.put("var/lib/dpkg/status", "".join(
        f"Package: {n}\nStatus: install ok installed\nVersion: {v}\nArchitecture: {arch}\n\n"
        for n, v, arch, *_ in rows))
    fixture.put(audit["STATES"], "".join(
        f"Package: {n}\nArchitecture: amd64\nAuto-Installed: 1\n\n" for n, _, _, mark, *_ in rows if mark == "auto"))
    copyright = projection["DOCKER"]["COPYRIGHT"]
    for name in (*audit["CAPS"], audit["KEYRING"], copyright):
        fixture.put(name, name)

    def metadata(item):
        name = item.name.removeprefix("./")
        item.uname = item.gname = ""
        item.uid = item.gid = 1000 if name.startswith(image.AGENT) else 0
        if item.isdir():
            item.mode = 0o755
        elif name in ("etc/shadow", "etc/gshadow"):
            item.gid, item.mode = 42, 0o640
        elif name in ("etc/passwd", "etc/group", "var/lib/dpkg/status", audit["STATES"], audit["KEYRING"], copyright):
            item.mode = 0o644
        elif name in audit["CAPS"]:
            item.mode = 0o755
            cap = bytes.fromhex(audit["CAPS"][name][0])
            item.pax_headers[audit["CAP"]] = cap.decode("utf-8", "surrogateescape")
        return item

    core = fixture.base / "ubuntu2404-agent.tar.gz"
    with tarfile.open(core, "x:gz") as archive:
        archive.add(fixture.root, arcname=".", filter=metadata)
    core.chmod(0o600)
    return core


class NoblePublicArchiveTests(unittest.TestCase):
    def test_cross_product_cache_rejected_before_seed_read(self):
        for distro, other, seed in (("debian-13", DISTRO, "debian13-public-seed.tar.gz"),
                                    (DISTRO, "debian-13", NAME)):
            with self.subTest(distro=distro), tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as tmp:
                work = Path(tmp)
                marker = work / f".prefetch-{other}"
                marker.mkdir(mode=0o700)
                for flag in (PIN, "--public-release-sha256"):
                    result = subprocess.run(
                        [sys.executable, "-IBS", ROOT / "image.py", "archive", "--distro", distro,
                         "--profile", "core", "--seed", work / seed, flag, "0" * 64,
                         "--cache", work, "--output", work.parent / (work.name + "-out")],
                        capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("应用缓存", result.stderr)
                    self.assertEqual(list(work.iterdir()), [marker])
                    self.assertFalse((work.parent / (work.name + "-out")).exists())

    def fixtures(self):
        self.samples = {}
        for profile in ("core", "agent", "full"):
            sample = self.samples[profile] = test_image.ImageTests()
            sample.base = self.work / profile
            sample.image = SimpleNamespace(**LOAD(str(ROOT / "image.py"),
                                                 init_globals={"DISTRO": DISTRO, "PROFILE": profile}))
            sample.fixture(sample.image)
        full = self.samples["full"]
        image = full.image
        models = full.root / image.MODEL_ROOT
        (models / "0123456789ab").rename(models / image.PROVISION["MODEL_REV"])
        for role in image.PROVISION["LICENSE_ROLES"]:
            full.put(self.samples["agent"].image.APP_DOC + role + ".txt", "fixture\n")
        for leaf in (".local/share/pnpm/bin/paseo", ".local/lib/dsh/node/bin/node",
                     *(f".local/share/pnpm/{image.SLUG}-apps/{name}" for name in (ESBUILD, CLI))):
            full.put(image.AGENT + leaf, leaf)
            (full.root / image.AGENT / leaf).chmod(0o755)
        full.put(image.AGENT + f".local/share/pnpm/{image.SLUG}-apps/{ESBUILD}", NATIVE)
        self.runtime_fixture(full)

    def runtime_fixture(self, full):
        """合成原生件只含 ABI 标记，不可执行；保留运行层完整的打包、检查与二次读取。"""
        self.runtime = self.work / "runtime"
        self.runtime.mkdir()
        layer = LOAD(str(LIB / "archive_runtime.py"))
        npm = self.work / "npm"
        for name in layer["BUILDER"]["NPM"]:
            commands = npm / name / "node_modules/.bin"
            commands.mkdir(parents=True)
            for leaf in ("package.json", "package-lock.json"):
                (npm / name / leaf).write_bytes((layer["LOCKS"] / name / leaf).read_bytes())
            (commands / name).symlink_to("../../package.json")
        for name in (*layer["NATIVE"], "paseo/node_modules/@getpaseo/server/dist/server/web-ui/index.html"):
            path = npm / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(NATIVE if name in layer["NATIVE"] else b"fixture")
        self.trees = {}
        self.bind_runtime(layer)
        self.artifacts = {}
        for role, name in layer["FILES"].items():
            path = self.runtime / name
            layer["pack"](npm if role == "npm-apps" else full.root / full.image.BETTER_PASEO_DIR, path)
            tree = hashlib.sha256()
            with tarfile.open(path) as archive:
                for item in archive:
                    digest = sha(archive.extractfile(item).read()) if item.isfile() else None
                    layer["TREE"]["_record"](tree, item.name, item.mode, item.uid, item.linkname or None,
                                             item.size, digest)
            self.trees[role] = layer["TREES"][role] = tree.hexdigest()
            self.artifacts[name] = layer["inspect"](path, role)
        manifest = layer["metadata"](self.artifacts)
        (self.runtime / layer["MANIFEST"]).write_bytes(manifest)
        self.runtime_sha = sha(manifest)

    def bind_runtime(self, layer):
        layer["TREES"].update(self.trees)
        layer["NATIVE"].update(dict.fromkeys(layer["NATIVE"], sha(NATIVE)))
        layer["APP"].BETTER_PASEO_TREE = self.samples["full"].paseo_tree

    def prepare(self, cache, inputs, distro, profile, *, runtime):
        self.assertEqual((cache, distro), (self.cache, DISTRO))
        sample = self.samples[profile]
        image = sample.image
        lean = self.samples["agent"] if image.FULL else sample
        names = {*image.TEAM_FILES, *image.CHEZ_FILES, *image.OPTIONAL_FILES,
                 *(name for name in lean.image.LEAN_FILES if name.startswith(image.AGENT)),
                 lean.image.NODE_HOME + "bin/node"}
        if image.FULL:
            self.assertEqual(runtime, inputs.parent / "runtime")
            self.assertEqual({p.name: sha(p.read_bytes()) for p in runtime.iterdir()},
                             {name: item["sha256"] for name, item in self.artifacts.items()})
            names.update(p.relative_to(sample.root).as_posix() for p in (sample.root / image.AGENT).rglob("*")
                         if p.is_symlink() or p.is_file())
        else:
            self.assertIsNone(runtime)
        entries = {}
        for name in names:
            path = sample.root / name
            if not os.path.lexists(path):
                path = lean.root / name
            link = os.readlink(path) if path.is_symlink() else None
            entries[name] = (None if link else path, stat.S_IMODE(path.lstat().st_mode),
                             1000 if name.startswith(image.AGENT) else 0, link)
        if image.FULL:
            LOAD(str(LIB / "archive_apps.py"))["_full_user_entries"](entries, image.TEAM)
        return entries

    def load_fixture(self, path, *args, **kwargs):
        module = LOAD(path, *args, **kwargs)
        path = Path(path)
        # 替代外部制品的期望摘要；保留实际包锁、APT 标记、能力字节、属主和权限校验。
        if path == LIB / "noble_public_projection.py":
            noble_apt_fixture.patch_apt(module)
        elif path == LIB / "kvm_noble_audit.py":
            module["expected"].__globals__["RING_SHA"] = sha(module["KEYRING"].encode())
            for name, (cap, before, _) in module["CAPS"].items():
                module["CAPS"][name] = cap, before, sha(name.encode())
        elif path == LIB / "noble_docker_notices.py":
            module["COPYRIGHT_SHA256"] = sha(module["COPYRIGHT"].encode())
        elif path == LIB / "noble_tools.py":
            tools = module["files"]()
            module["files"] = lambda: {n: (sha(b"fixture\n"), mode) for n, (_, mode) in tools.items()}
        elif path == ROOT / "image.py" and module["DISTRO"] == DISTRO:
            files = module["CHEZ_FILES"]
            files.update({n: (sha(b"fixture\n"), mode) for n, (_, mode) in files.items()})
            files = module["LIGHTPANDA_FILES"]
            files.update(dict.fromkeys(files, sha(b"fixture\n")))
            files = module["OPTIONAL_FILES"]
            files.update({n: sha(n.encode()) for n in files})
            if module["FULL"]:
                full = self.samples["full"]
                module["verify_image"].__globals__["BETTER_PASEO_TREE"] = full.paseo_tree
                module["MAGPIE_LOCK"]["treeSha256"] = full.magpie_tree
                skills = module["SKILL_HASHES"]
                skills.update(dict.fromkeys(skills, module["skill_digest"]({"SKILL.md": (b"fixture", 0o644)})))
                # esbuild 的 JS 入口摘要在 full_links 内固定；仅映射该夹具原件。
                original = module["digest"]
                leaf = f".local/share/pnpm/{module['SLUG']}-apps/{CLI}"

                def digest(file):
                    if file == full.root / module["AGENT"] / leaf and file.read_bytes() == leaf.encode():
                        return "3d1037d9a128440856daec17f4358ebb465b73823858a88a5fe1ce702cc17944"
                    return original(file)

                module["verify_image"].__globals__["digest"] = digest
        elif path == LIB / "archive_apps.py":
            module["prepare"] = self.prepare
        elif path == LIB / "archive_runtime.py":
            self.bind_runtime(module)
        return module

    def invoke(self, profile="core", *, seed=None, distro=DISTRO, trust=PIN, digest=None, extra=(), error=None):
        seed = seed or self.seed
        args = [str(ROOT / "image.py"), "archive", "--distro", distro, "--profile", profile,
                "--seed", str(seed), trust, digest or sha(seed.read_bytes()), "--cache", str(self.cache),
                "--output", str(self.out), *extra]
        log = io.StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(log), redirect_stderr(log):
            code = LOAD(args[0])["main"]()
        self.assertEqual(code, 1 if error else 0, log.getvalue())
        if error:
            self.assertIn(error, log.getvalue())
            if self.out != self.existing:
                self.assertFalse(self.out.exists())
        self.assertFalse(list(self.work.glob(".archive-*")))
        self.assertEqual(list(self.cache.iterdir()), [])

    def check_dry_run(self, original, pin):
        public = runpy.run_path(str(LIB / "noble_public_seed.py"))
        self.assertEqual(public["APPROVED_RELEASES"], ())
        args = SimpleNamespace(dry_run=True, token_stdin=False, distro=DISTRO, seed=self.seed, result=None,
                               result_sha256=None, chunk_mib=4, timeout=60, retries=0, core_sha256=original,
                               seed_sha256=pin, revision="a" * 40)
        log = io.StringIO()
        with redirect_stdout(log), patch.object(sys, "stdin", None):
            digest = public["dry_run"](args)
        result = public["PROJECTION"]["docker_result"](original)
        raw = public["manifest"](args.revision, result, self.seed.stat().st_size, pin)
        self.assertEqual(digest, "sha256:" + sha(raw))
        for text in (digest, "唯一层=sha256:" + pin, "ghcr.io/" + public["PACKAGE"]):
            self.assertIn(text, log.getvalue())
        self.assertEqual(sha(self.seed.read_bytes()), pin)

    def test_locked_projection_and_offline_cli(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="noble-archive.")))
        if not sys.flags.isolated:
            subprocess.run([sys.executable, "-IBS", "-c",
                            "import sys, unittest; sys.path.insert(0, 'tests'); unittest.main(module=None)",
                            "test_noble_public_archive.NoblePublicArchiveTests." + self._testMethodName],
                           cwd=ROOT, check=True, timeout=90, stdin=subprocess.DEVNULL,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": str(self.work)})
            return
        self.cache = self.work / "cache"
        self.cache.mkdir(mode=0o700)
        self.enterContext(patch("socket.socket", side_effect=AssertionError("禁止联网")))
        self.fixtures()
        self.enterContext(patch.object(runpy, "run_path", self.load_fixture))
        projection = runpy.run_path(str(LIB / "noble_public_projection.py"))
        core = synthetic_core(self.samples["core"], projection)
        original = sha(core.read_bytes())
        self.seed = self.work / "projection" / NAME
        projection["project_docker"](core, original, self.seed.parent)
        self.assertEqual(sha(core.read_bytes()), original)
        self.assertEqual(list(self.seed.parent.iterdir()), [self.seed])
        pin = sha(self.seed.read_bytes())
        image = self.samples["core"].image
        with tarfile.open(self.seed) as archive:
            names = {item.name.removeprefix("./") for item in archive}
            self.assertTrue(projection["notices"]().keys() <= names)
            self.assertTrue(names.isdisjoint((*image.CHEZ_FILES, *image.LIGHTPANDA_FILES, *image.LEAN_LINKS)))
            self.assertEqual(archive.extractfile("./" + image.MARKER).read(), b"ubuntu2404-public-seed-v2\n")
        self.check_dry_run(original, pin)

        self.existing = self.work / "out-core"
        runtime = ("--runtime", str(self.runtime), "--runtime-sha256", self.runtime_sha)
        for profile in ("core", "agent", "full"):
            with self.subTest(profile=profile):
                self.out = self.work / ("out-" + profile)
                self.invoke(profile, extra=runtime if profile == "full" else ())
                target = self.out / "files/ubuntu2404-agent.tar.gz"
                projection["check_metadata"](target)
                with tarfile.open(target) as archive:
                    expected = self.samples[profile].image
                    self.assertEqual(archive.extractfile("./" + image.MARKER).read(), expected.MARKER_TEXT.encode())
                    names = {item.name.removeprefix("./") for item in archive}
                    self.assertTrue(image.LIGHTPANDA_FILES.keys() <= names)
                    self.assertEqual(image.AGENT + ".local/bin/opencode" in names, profile != "core")
                    self.assertEqual(image.UNIT_PATH + "paseo.service" in names, profile == "full")
                    if profile == "full":
                        prefix = "./home/agent/.local/share/pnpm/ubuntu2404-agent-apps/"
                        self.assertEqual(archive.getmember(prefix + ESBUILD).linkname, prefix + CLI)
        self.out = self.existing
        target = self.out / "files/ubuntu2404-agent.tar.gz"
        before = sha(target.read_bytes())
        self.invoke(error="输出目录")
        self.assertEqual(sha(target.read_bytes()), before)
        self.out = self.work / "rejected"
        self.invoke(distro="debian-13", error="Debian 13")
        self.invoke(trust="--public-release-sha256", error="未登记")
        self.invoke(digest="0" * 64, error="摘要不符")
        self.invoke("full", error="runtime")
        self.invoke("full", extra=runtime[:2], error="runtime")
        self.invoke("full", extra=runtime[2:], error="runtime")
        self.invoke("full", extra=runtime[:-1] + ("0" * 64,), error="SHA-256")
        self.invoke("agent", extra=runtime, error="不接受运行层")
        self.invoke("core", extra=runtime, error="不接受运行层")
        renamed = self.work / "debian13-public-seed.tar.gz"
        renamed.write_bytes(self.seed.read_bytes())
        self.invoke(seed=renamed, error="原名")
        # 改动后重算真实摘要，确保体内标记、权限和 Noble 特有元数据无法靠改名绕过。
        for name, data, error in ((image.MARKER, b"debian13-public-seed-v2\n", "构建标记"),
                                  (image.MARKER, b"ubuntu2404-public-seed-v1\n", "构建标记"),
                                  (image.MARKER, image.MARKER_TEXT.encode(), "构建标记"),
                                  ("etc/machine-id", b"used", "machine-id"),
                                  ("var/lib/dpkg/status", b"Package: wrong\n", "系统锁"),
                                  (projection["AUDIT"]["STATES"], b"wrong", "Noble 元数据")):
            with self.subTest(name=name, data=data):
                bad = self.work / NAME
                projection["TREE"]["rewrite"](self.seed, bad, {name: (data, 0o644, 0, None)}, {name})
                try:
                    self.invoke(seed=bad, error=error)
                finally:
                    bad.unlink()
        # 正式 rewrite 拒绝替换带能力的成员；单独重封一份只缺 ping 能力的反例。
        bad = self.work / NAME
        with tarfile.open(self.seed) as src, tarfile.open(bad, "x:gz") as dest:
            for item in src:
                if item.name.removeprefix("./") == "usr/bin/ping":
                    del item.pax_headers[projection["AUDIT"]["CAP"]]
                dest.addfile(item, src.extractfile(item) if item.isfile() else None)
        self.invoke(seed=bad, error="Noble 元数据")
        # 即便快照和种子通过，装配后的制品损坏也不能发布。
        (self.samples["core"].root / image.AGENT / ".local/bin/lightpanda").write_bytes(b"bad")
        self.invoke(error="Lightpanda 制品摘要")
        self.assertEqual(sha(self.seed.read_bytes()), pin)
