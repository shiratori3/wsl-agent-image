"""只用合成成员检查 Noble 投影边界，不运行归档程序、不设置文件能力。"""

import io
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import noble_apt_fixture as apt
import test_image


ROOT = Path(__file__).resolve().parents[1]
P = runpy.run_path(str(ROOT / "lib/noble_public_projection.py"))
D = P["DOCKER"]
A = P["AUDIT"]
SHA = P["BUILD"]["sha"]
ROWS = D["TARGETS"]["system_lock"](P["DISTRO"])
STATUS = "var/lib/dpkg/status"
PACKAGES = "".join(f"Package: {name}\nStatus: install ok installed\nVersion: {version}\nArchitecture: {arch}\n\n"
                   for name, version, arch, *_ in (row.split() for row in ROWS)).encode()
STATES = "".join(f"Package: {name}\nArchitecture: amd64\nAuto-Installed: 1\n\n"
                 for name, _, _, mark, *_ in (row.split() for row in ROWS) if mark == "auto").encode()


class NobleProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="noble-projection.")))
        self.path = self.work / P["NAME"]

    def test_identity(self):
        self.assertEqual(P["MARKER"], "ubuntu2404-public-seed-v2\n")
        self.assertEqual(P["NAME"], "ubuntu2404-public-seed.tar.gz")
        image = P["image_module"]()
        roots = P["roots"](image)
        self.assertFalse(roots.intersection(image["TOOL_FILES"]))
        self.assertIn("home/agent/.local/share/doc/ubuntu2404-agent-apps", roots)
        for override in ({"DISTRO": "debian-13"}, {"PROFILE": "full"}):
            with self.assertRaises(ValueError):
                P["roots"](image | override)
        self.assertEqual(P["docker_result"]("a" * 64)["system_lock_sha256"],
                         "76badb27715edf144f34b2545f0902c12dfcd46703f6576a7205c29b39fd8540")
        self.assertEqual(P["recipe"](), P["recipe"]("docker-locked"))
        hashes = P["PLAN"]["source_hashes"]
        with patch.dict(P["PLAN"], source_hashes=lambda files: {
                name: ("0" * 64 if name == "lib/kvm_noble.py" else digest)
                for name, digest in hashes(files).items()}):
            changed = P["recipe"]()
        self.assertNotEqual(changed, P["recipe"]())
        with self.assertRaises(ValueError):
            P["recipe"]("mkosi-v26")
        with self.assertRaises(ValueError):
            P["project_docker"](self.work / "debian13-agent.tar.gz", "a" * 64, self.work / "out")
        self.assertFalse((self.work / "out").exists())

    def test_notices_bind_five_noble_packages(self):
        notices = P["notices"]()
        self.assertEqual(len(notices), 7)
        self.assertNotIn(D["COPYRIGHT"], notices)
        self.assertEqual(len(D["PINS"]), 5)
        for package, (version, digest) in D["PINS"].items():
            for old in (version, digest):
                rows = [row.replace(old, "wrong") if row.startswith(package + " ") else row for row in ROWS]
                with self.subTest(package=package, old=old), patch.dict(D["TARGETS"], system_lock=lambda _: rows), \
                        self.assertRaisesRegex(ValueError, package):
                    P["notices"]()
        with patch.dict(D["TARGETS"]["system_lock"].__globals__, NOBLE_LOCK_SHA256="0" * 64), \
                self.assertRaisesRegex(ValueError, "摘要"):
            P["notices"]()
        original = Path.read_bytes
        with patch.object(Path, "read_bytes", lambda p: b"bad" if p.name == "NOTICE" else original(p)), \
                self.assertRaisesRegex(ValueError, "上游原文"):
            P["notices"]()

    def test_apt_locks_match_build(self):
        self.assertEqual(P["APT_FILES"][apt.KEY_PATH],
                         ("1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570", 0o644))
        for mode in ("aliyun", "official"):
            data = subprocess.check_output(
                ["bash", "-c", 'source "$1"; docker_sources', "test", ROOT / "lib/base.sh"],
                cwd=self.work, env={"PATH": "/usr/bin:/bin", "AGENT_DISTRO": P["DISTRO"],
                                    "DEBIAN13_AGENT_DOCKER_SOURCE": mode})
            self.assertEqual(P["APT_FILES"][apt.DOCKER] == (SHA(data), 0o644), mode == "official")
        projection = runpy.run_path(str(ROOT / "lib/noble_public_projection.py"))
        apt.patch_apt(projection)
        self.assertEqual(projection["APT_FILES"][apt.KEY_PATH], (SHA(apt.KEY), 0o644))
        self.assertNotEqual(P["APT_FILES"][apt.KEY_PATH], projection["APT_FILES"][apt.KEY_PATH])

    def test_metadata(self):
        # 仅替换小样本摘要，保留真实能力字节、路径、模式、554 项版本和 APT 标记。
        files = {name: (name.encode(), mode, cap) for name, (mode, _, cap) in A["expected"]("core").items()}
        caps = {name: (cap, before, SHA(name.encode())) for name, (cap, before, _) in A["CAPS"].items()}
        self.assertEqual(len(caps), 3)
        self.enterContext(patch.dict(A["expected"].__globals__, CAPS=caps, RING_SHA=SHA(A["KEYRING"].encode())))
        tools = {name: (SHA(name.encode()), mode) for name, (_, mode) in P["TOOLS"]["files"]().items()}
        self.assertEqual(len(tools), 4)
        self.enterContext(patch.dict(P["TOOLS"], files=tools.copy))
        self.enterContext(patch.dict(D, COPYRIGHT_SHA256=SHA(b"copyright")))
        files.update({name: (name.encode(), mode, None) for name, (_, mode) in tools.items()})
        files[D["COPYRIGHT"]] = b"copyright", 0o644, None
        files.update({name: (data, 0o644, None) for name, data in P["notices"]().items()})
        files[STATUS] = PACKAGES, 0o644, None
        files[A["STATES"]] = STATES, 0o644, None
        fixture = test_image.ImageTests()
        fixture.root = self.work / "fixture"
        self.enterContext(patch.dict(P["APT_FILES"]))
        apt_files = apt.add_apt(fixture, P)
        files.update({name: (data, 0o644, None) for name, data in apt_files.items()})

        def check(target=None, fault=None, *, original=False, extra=None):
            with tarfile.open(self.path, "w:gz") as archive:
                auth = tarfile.TarInfo("./etc/apt/auth.conf.d")
                auth.type, auth.mode = tarfile.DIRTYPE, 0o755
                archive.addfile(auth)
                members = files | {"other": (b"x", 0o644, None)} | (extra or {})
                for name, (data, mode, cap) in members.items():
                    item = tarfile.TarInfo("./" + name)
                    item.uid = item.gid = int(name == "other")
                    if name == target:
                        if fault == "missing":
                            continue
                        if fault == "content":
                            data = data.replace(b"Version: ", b"Version: 99", 1) if name == STATUS else data + b"x"
                        if fault == "cap":
                            cap = None if cap else b"\x01"
                        if fault == "owner":
                            item.uid = 1000
                        if fault == "mode":
                            mode = 0o600
                        if fault in ("alias", "symlink"):
                            item.type = tarfile.LNKTYPE if fault == "alias" else tarfile.SYMTYPE
                            item.linkname = "./" + apt.KEY_PATH
                            data = b""
                    if cap:
                        item.pax_headers[A["CAP"]] = cap.decode("utf-8", "surrogateescape")
                    item.mode, item.size = mode, len(data)
                    archive.addfile(item, io.BytesIO(data))
            P["check_metadata"](self.path, original=original)

        check()
        check(original=True)
        check(extra={"etc/apt/apt.conf.d/10periodic": (b'APT::Periodic::Enable "1";', 0o644, None)})
        official = apt_files[apt.DOCKER]
        for name in apt_files:
            for fault in ("content", "mode", "alias", "symlink"):
                with self.subTest(name=name, fault=fault), self.assertRaises(ValueError):
                    check(name, fault, original=True)
        for name, data in (("etc/apt/sources.list", b"deb https://extra.invalid noble main"),
                           ("etc/apt/sources.list.d/extra.sources", official),
                           ("etc/apt/sources.list.d/extra.list", b"deb file:/tmp noble main"),
                           ("etc/apt/auth.conf", b"machine fixture"),
                           ("etc/apt/auth.conf.d/extra.conf", b"machine fixture"),
                           ("etc/apt/apt.conf.d/99redirect", b'Dir::Etc::sourceparts "/tmp";'),
                           ("etc/apt/apt.conf.d/99redirect", b'Dir::Etc "/tmp";'),
                           ("etc/apt/apt.conf.d/99proxy", b'Acquire::https::Proxy "https://fixture@host";'),
                           (apt.DOCKER, official.replace(b"noble", b"jammy")),
                           (apt.DOCKER, official.replace(b"download.docker.com", b"mirrors.aliyun.com/docker-ce")),
                           (apt.DOCKER, official.replace(b"download.docker.com", b"extra.invalid")),
                           (apt.DOCKER, official.replace(b"9DC85822", b"00000000")),
                           (apt.UBUNTU, apt_files[apt.UBUNTU].replace(b"https://", b"https://fixture@"))):
            with self.subTest(name=name, data=data), self.assertRaisesRegex(ValueError, "APT"):
                check(extra={name: (data, 0o644, None)})
        for name, fault in (("etc/apt/sources.list.d", "symlink"), ("alias", "alias")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check(name, fault, extra={name: (b"", 0o644, None)})
        with self.assertRaisesRegex(ValueError, "containerd.io"):
            check(D["COPYRIGHT"], "missing", original=True)
        for name in files:
            for fault in ("missing", "content", "owner"):
                with self.subTest(name=name, fault=fault), self.assertRaises(ValueError):
                    check(name, fault)
        for name in (*caps, "other"):
            with self.subTest(name=name, fault="cap"), self.assertRaises(ValueError):
                check(name, "cap")

    def test_seed_marker_accounts_and_notices(self):
        image = P["image_module"]()
        fixture = test_image.ImageTests()
        fixture.base = self.work
        fixture.fixture(SimpleNamespace(**image))
        fixture.put(image["MARKER"], P["MARKER"])
        fixture.put("etc/group", "root:x:0:\nagent:x:1000:\nsudo:x:27:\ndocker:x:998:\nshadow:x:42:\n")
        fixture.put("etc/gshadow", "".join(f"{g}:!::\n" for g in ("root", "agent", "sudo", "docker", "shadow")))
        fixture.put(STATUS, PACKAGES)
        for name, data in P["notices"]().items():
            fixture.put(name, data)
        deferred = P["roots"](image)

        def metadata(item):
            name = item.name.removeprefix("./")
            if P["TREE"]["_selected"](name, deferred):
                return None
            item.uid = item.gid = 1000 if name.startswith("home/agent/") else 0
            if item.isdir():
                item.mode = 0o755
            elif name in ("etc/shadow", "etc/gshadow"):
                item.gid, item.mode = 42, 0o640
            elif name in ("etc/passwd", "etc/group", STATUS) or name.startswith("usr/share/doc/docker-"):
                item.mode = 0o644
            return item

        def verify():
            with tarfile.open(self.path, "w:gz") as archive:
                archive.add(fixture.root, arcname=".", filter=metadata)
            self.path.chmod(0o600)
            P["verify"](self.path, P["BUILD"]["file_sha"](self.path))

        # 此处只测公开种子分派和母版约束，系统元数据已单独覆盖。
        load = runpy.run_path
        policy = P | {"check_metadata": lambda _: None}
        self.enterContext(patch.object(runpy, "run_path", lambda path, *a, **kw:
                                      policy if Path(path).name == "noble_public_projection.py" else load(path, *a, **kw)))
        self.enterContext(patch.dict(P["verify"].__globals__, image_module=lambda: image))
        self.enterContext(patch.dict(image["verify_image"].__globals__,
                                     TOOL_FILES={k: (SHA(b"fixture\n"), m) for k, (_, m) in image["TOOL_FILES"].items()}))
        verify()
        with self.assertRaisesRegex(ValueError, "摘要"):
            P["verify"](self.path, "0" * 64)
        for name, data, reason in ((image["MARKER"], image["MARKER_TEXT"], "构建标记"),
                                   (image["MARKER"], "ubuntu2404-public-seed-v1\n", "构建标记"),
                                   (image["MARKER"], "debian13-public-seed-v2\n", "构建标记"),
                                   ("etc/machine-id", "initialized", "machine-id"),
                                   ("etc/shadow", "root:!:21000::::::\nagent:!:1::::::\n", "首次改密"),
                                   (next(iter(P["notices"]())), "wrong", "Docker 通知")):
            target = fixture.root / name
            original = target.read_bytes()
            fixture.put(name, data)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, reason):
                verify()
            target.write_bytes(original)
