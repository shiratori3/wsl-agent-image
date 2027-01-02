"""封包和离线验收只使用本轮创建的临时目录。"""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit


IMAGE = Path(__file__).resolve().parents[1] / "image.py"
TMP = IMAGE.parent / ".tmp"
SPEC = importlib.util.spec_from_file_location("debian13_agent_image", IMAGE)
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)
DOCS, UPGRADE = image.delivery_modules()
HOOKS = "\n".join(image.INIT_BRANCH) + "\n"


class SeedContractTests(unittest.TestCase):
    def test_core_and_projection_do_not_load_delivery_modules(self):
        load = runpy.run_path
        excluded = {"delivery_docs.py", "upgrade_payload.py", "update_packages.py"}

        def linux_only(path, **kwargs):
            self.assertNotIn(Path(path).name, excluded)
            return load(path, **kwargs)

        with patch.object(runpy, "run_path", linux_only):
            for module in ("public_projection.py", "noble_public_projection.py"):
                projection = load(str(IMAGE.parent / "lib" / module))
                self.assertEqual(projection["image_module"]()["PROFILE"], "core")
                plan = projection["PLAN"]
                with patch.dict(plan, source_hashes=Mock(wraps=plan["source_hashes"])):
                    projection["docker_recipe"]()
                    for call in plan["source_hashes"].call_args_list:
                        self.assertTrue(excluded.isdisjoint(Path(p).name for p in call.args[0]))

    def test_locked_core_checks_distribution_capabilities(self):
        TMP.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TMP) as directory:
            path = Path(directory) / "fixture.tar.gz"
            with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
                item = tarfile.TarInfo("usr/bin/unexpected")
                item.pax_headers = {"SCHILY.xattr.security.capability": "unexpected"}
                archive.addfile(item)
            for distro, error in (("debian-13", "扩展权限属性"), ("ubuntu-24.04", "Noble 元数据")):
                core = runpy.run_path(str(IMAGE), init_globals={"DISTRO": distro, "PROFILE": "core"})
                with self.assertRaisesRegex(ValueError, error):
                    core["verify_image"](path, locked=True)


class ImageTests(unittest.TestCase):
    def setUp(self):
        TMP.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="debian13-agent-pack.", dir=TMP)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.fixture(image)

    def fixture(self, image):
        self.distro = image.DISTRO
        self.profile = image.PROFILE
        self.root = self.base / "rootfs"
        self.out = self.base / ("out" if self.distro == "debian-13" else image.SLUG)
        self.archive = self.out / image.SPEC["archive"]
        self.put(image.MARKER, image.MARKER_TEXT)
        self.put("usr/lib/os-release", 'ID={id}\nVERSION_ID="{version}"\nVERSION_CODENAME={codename}\n'.format(**image.SPEC))
        (self.root / "etc/os-release").symlink_to("../usr/lib/os-release")
        packages = ["dpkg", "libatomic1"]
        self.put("var/lib/dpkg/status", "".join(
            f"Package: {name}\nStatus: install ok installed\nArchitecture: amd64\n\n"
            for name in packages))
        self.put("etc/machine-id", "")
        self.put(image.LINGER, "")
        (self.root / image.LINGER).chmod(0o644)
        self.put("etc/passwd", "root:x:0:0:root:/root:/bin/bash\nagent:x:1000:1000::/home/agent:/bin/zsh\n")
        self.put("etc/shadow", "root:!:21000::::::\nagent:!:0::::::\n")
        self.put("etc/group", "root:x:0:\nagent:x:1000:\nsudo:x:27:\ndocker:x:998:\n")
        for startup in image.SHELL_STARTUP:
            self.put(startup, "\n".join(image.INIT_BRANCH) + "\n")
            (self.root / startup).chmod(0o644)
        for path in (*image.REQUIRED_FILES, *image.EXECUTABLES):
            self.put(path, "fixture\n")
            if path in image.LIGHTPANDA_FILES:
                (self.root / path).chmod(0o644)
            if path in image.EXECUTABLES:
                (self.root / path).chmod(0o755)
        for path, (_, mode) in image.TOOL_FILES.items():
            self.put(path, "fixture\n")
            (self.root / path).chmod(mode)
        for name, (source, _) in image.PINNED_SCRIPTS.items():
            data = source.read_bytes()
            if source.parent == IMAGE.parent / "assets/base" and name != image.WSLG_RESTART:
                data = image.TEAM["runtime"](data)
            if name == image.WINDOWS_BIND and not image.FULL:
                data = data.replace(f"{image.SLUG}-v1".encode(), image.MARKER_TEXT.strip().encode())
                data = data.replace("；已改密的 agent 可运行 just -g recover windows rebind 系统目录".encode(), b"")
            (self.root / name).write_bytes(data)
        for name, target in image.WINDOWS_LINKS.items():
            (self.root / name).symlink_to(target)
        (self.root / image.TEAM["LICENSE"]).chmod(0o644)
        for name in image.OPTIONAL_FILES:
            self.put(name, name)
            (self.root / name).chmod(0o644)
        for unit in image.USER_UNITS:
            self.put(image.UNIT_PATH + unit, "[Unit]\n")
            wants = self.root / image.UNIT_PATH / "default.target.wants"
            wants.mkdir(exist_ok=True)
            (wants / unit).symlink_to(f"../{unit}")
        for path, source in {
            "etc/resolv.conf": "base/resolv.conf",
            "etc/wsl.conf": "base/wsl.conf",
            image.MISE_CONFIG: "apps/mise.toml",
            **{path: "apps/" + source for path, source in image.PACKAGE_SOURCES.items()},
        }.items():
            self.put(path, (IMAGE.parent / "assets" / source).read_text())
        if image.FULL:
            self.service_fixture(image)
        else:
            self.paseo_tree = ""
            for name, target in image.LEAN_LINKS.items():
                link = self.root / name
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target)
        for name, (data, mode, _) in image.TEAM_FILES.items():
            self.put(name, data)
            (self.root / name).chmod(mode)
        (self.root / "usr/local/share" / image.SLUG).chmod(0o755)
        for name, target in image.SKILL_LINKS.items():
            self.put(target.lstrip("/") + "/SKILL.md", "fixture")
            (self.root / target.lstrip("/") / "SKILL.md").chmod(0o644)
            link = self.root / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        version = tomllib.loads((self.root / image.MISE_CONFIG).read_text())["tools"]["node"]
        node = image.AGENT + f".local/share/mise/installs/node/{version}/bin/node"
        self.put(node, "fixture")
        (self.root / node).chmod(0o755)

    def service_fixture(self, image):
        for name in image.MODEL_FILES:
            self.put(image.MODEL_ROOT + "0123456789ab/" + name, "fixture")
        self.put(image.BETTER_PASEO_MANIFEST, json.dumps({
            "id": "better-paseo", "requirements": {"paseo": ">=0.20.0"},
        }))
        self.put(image.BETTER_PASEO_PACKAGE, json.dumps({
            "name": "better-paseo", "version": "1.12.0", "license": "MIT",
        }))
        self.put(image.BETTER_PASEO_DIR + "/shared/update-check.ts", "fixture")
        # 仅在构造干净样本时记录一次，不随之后的篡改重新计算。
        self.paseo_tree = image.PROVISION["better_paseo_digest"](self.root / image.BETTER_PASEO_DIR)
        entries = []
        for slug, spec in image.MAGPIE_LOCK["packages"].items():
            plugin = f"{image.MAGPIE_DIR}/{slug}"
            entries.append({"spec": f"/{plugin}", "autoUpdate": "off", "off": True})
            for name in image.PROVISION["magpie_files"](slug, spec):
                self.put(f"{plugin}/{name}", "fixture")
            self.put(f"{plugin}/package.json", json.dumps({
                "name": spec["name"], "version": spec["version"], "license": "MIT",
                "type": "module", "main": "./opencode.mjs", "exports": {".": "./opencode2.mjs"},
                "files": [*spec["files"], *(n.split("/")[0] for n in spec["notices"])],
            }))
        root = self.root / image.MAGPIE_DIR
        self.magpie_tree = image.magpie_digest({
            p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()})
        self.put(image.MAGPIE_CONFIG, json.dumps({"plugins": entries}, indent=2) + "\n")

    def put(self, target, value):
        path = self.root / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else value.encode())

    def test_official_history_is_pinned(self):
        name = image.TEAM["BUNDLE"]
        self.put(name, image.TEAM_FILES[name][0] + b"x")
        self.assertIn(name, self.pack().stderr)

    def invoke(self, *args, owner=0):
        # 普通用户构造测试归档时，仅设置 tar 元数据，不修改宿主文件属主。
        fixture = """
import hashlib, sys, importlib.util
spec = importlib.util.spec_from_file_location("image", sys.argv.pop(1))
image = importlib.util.module_from_spec(spec)
image.DISTRO = sys.argv.pop(1)
image.PROFILE = sys.argv.pop(1)
spec.loader.exec_module(image)
image.BETTER_PASEO_TREE = sys.argv.pop(1)
image.MAGPIE_LOCK["treeSha256"] = sys.argv.pop(1)
image.TEAM_FILES = {k: (b, mode, 0) for k, (b, mode, _) in image.TEAM_FILES.items()}
image.SKILL_HASHES = dict.fromkeys(image.SKILL_HASHES, image.skill_digest({"SKILL.md": (b"fixture", 0o644)}))
image.CHEZ_FILES = {k: (hashlib.sha256(b'fixture\\n').hexdigest(), mode)
                    for k, (_, mode) in image.CHEZ_FILES.items()}
image.TOOL_FILES = {k: (hashlib.sha256(b'fixture\\n').hexdigest(), mode)
                    for k, (_, mode) in image.TOOL_FILES.items()}
image.OPTIONAL_FILES = {k: hashlib.sha256(k.encode()).hexdigest() for k in image.OPTIONAL_FILES}
image.LIGHTPANDA_FILES = dict.fromkeys(image.LIGHTPANDA_FILES, hashlib.sha256(b'fixture\\n').hexdigest())
sys.exit(image.main())
"""
        profile = [] if self.profile == "full" else ["--profile", self.profile]
        return subprocess.run([sys.executable, "-B", "-c", fixture, str(IMAGE), self.distro, self.profile,
                               self.paseo_tree, getattr(self, "magpie_tree", ""), args[0], "--distro", self.distro,
                               *profile, *map(str, args[1:])],
                              env={**os.environ, "TAR_OPTIONS": f"--owner={owner} --group=0"},
                              text=True, capture_output=True, timeout=10)

    def pack(self):
        return self.invoke("pack", "--rootfs", self.root, "--output", self.out, "--version", "1.0")

    def assertSuccessful(self, result):
        self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")

    def assertBaseDelivery(self, root, archive):
        self.assertEqual({p.name for p in root.iterdir()},
                         {"Prepare-WSL.ps1", "Prepare-WSL.bat", "请先阅读.md", "files"})
        self.assertEqual({p.name for p in (root / "files").iterdir()},
                         {archive, "packages.json", "upgrade-commands.py", "SHA256SUMS.txt",
                          "快速开始.md", "常见问题与排障.md", "发行版说明.md"})
        docs = {root / name: (root / name).read_text(encoding="utf-8") for name in DOCS["DOCUMENTS"]}
        detail = docs[root / "files/发行版说明.md"]
        notice = next(line for line in detail.splitlines() if line.startswith(">"))
        spec = image.TARGETS["target"](self.distro)
        other = "ubuntu" if self.distro == "debian-13" else "debian"
        portable = json.loads((root / "files/packages.json").read_bytes())["winc"]["fileName"]
        self.assertIn(portable, detail)
        self.assertIn(portable.removesuffix(".zip") + r"\winc.exe", docs[root / "files/快速开始.md"])
        win_archive = rf"files\{archive}"
        self.assertIn(rf"Get-FileHash .\{win_archive} | Format-List Path, Hash",
                      docs[root / "files/快速开始.md"].splitlines())
        if self.distro == "ubuntu-24.04":
            self.assertIn("仅供本人内部试装", notice)
            self.assertIn("未做 Windows 或 WSL 实机验证", notice)
            for text in ("http://localhost:5173/", "校验并打开 Winc", "只准备 Windows 程序",
                         "自动部署内置服务端", "尚未实机验证"):
                self.assertIn(text, detail)
            self.assertNotIn("未接入部署向导", detail)
        for text in ("Windows", "F12", "WSLg", "Lightpanda"):
            self.assertIn(text, detail)
        self.assertNotIn("just -g config run chromium", detail)
        for path, text in docs.items():
            self.assertIn(spec["title"], text)
            self.assertIn(f"`{win_archive}`", text, path)
            self.assertNotIn(f"`{spec['archive']}`", text, path)
            self.assertIn(notice, text.splitlines())
            self.assertNotIn(other, text.lower())
            self.assertNotRegex(text, r"\{\{|\}\}")
            for link in re.findall(r"\]\(([^)]+)\)", text):
                url = urlsplit(link)
                if url.scheme or url.netloc:
                    continue
                self.assertNotIn("\\", unquote(link), (path, link))
                target = (path.parent / unquote(url.path)).resolve() if url.path else path
                self.assertIn(target, docs, (path, link))
                if url.fragment:
                    headings = re.findall(r"^#{1,6} +(.+)$", docs[target], re.MULTILINE)
                    anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                    self.assertIn(unquote(url.fragment), anchors, (path, link))
        for name in DOCS["DOCUMENTS"][1:]:
            self.assertIn(f"]({name}", docs[root / "请先阅读.md"])

    def test_debian_rejects_chromium(self):
        self.put("usr/bin/chromium", "obsolete")
        self.assertIn("已移除的浏览器", self.pack().stderr)

    def test_lightpanda_locked_bytes(self):
        for name in image.LIGHTPANDA_FILES:
            path = self.root / name
            path.write_bytes(b"tampered")
            self.assertIn("Lightpanda 制品摘要不符", self.pack().stderr)
            path.write_bytes(b"fixture\n")
            mode = path.stat().st_mode & 0o777
            path.chmod(0o641 if name in image.EXECUTABLES else 0o744)
            self.assertIn("Lightpanda 文件类型、属主或权限不符", self.pack().stderr)
            path.chmod(mode)

    def test_document_templates_and_optional_winc(self):
        docs = self.base / "docs"
        (docs / "common").mkdir(parents=True)
        (docs / "distributions").mkdir()
        for name in DOCS["COMMON"]:
            (docs / "common" / Path(name).name).write_text("{{notice}}\n{{title}} {{archive}} {{prefix}} {{winc_dir}}")
        detail = docs / "distributions/debian-13.md"
        detail.write_text("> {{slug}}\n> 第二行")
        render = DOCS["render"]
        result = render(self.base, "debian-13", {})
        self.assertEqual(result["请先阅读.md"].decode(),
                         "> debian13-agent\nDebian 13 Agent files/debian13-agent.tar.gz debian13 Winc-<版本>-windows-x64-portable")
        stem = "Winc-9.9.9-windows-x64-portable"
        data = {"winc": {"fileName": stem + ".zip"}}
        for distro in ("debian-13", "ubuntu-24.04"):
            (docs / "distributions" / f"{distro}.md").write_text("> {{slug}}\n{{archive}}\n{{win_archive}}")
            self.assertTrue(render(self.base, distro, data)["请先阅读.md"].endswith(stem.encode()))
            detail_text = render(self.base, distro, data)["files/发行版说明.md"].decode()
            slug = image.TARGETS["target"](distro)["slug"]
            self.assertEqual(detail_text.splitlines(), [f"> {slug}", f"files/{slug}.tar.gz", rf"files\{slug}.tar.gz"])
            wrong = stem.replace("x64", "arm64")
            for bad in (wrong, "../" + stem, "tools\\" + stem, stem + "`", stem + "\n", stem.replace(".", "x")):
                with self.subTest(distro=distro, bad=bad), self.assertRaisesRegex(ValueError, "ZIP 文件名"):
                    render(self.base, distro, {"winc": {"fileName": bad + ".zip"}})
        for bad in ("{{unknown}}", "{{title.upper}}", "ubuntu2404-agent"):
            (docs / "common/请先阅读.md").write_text("{{notice}}\n" + bad)
            with self.assertRaises(ValueError):
                render(self.base, "debian-13", {})
        (docs / "common/请先阅读.md").unlink()
        with self.assertRaisesRegex(ValueError, "缺少普通文档模板"):
            render(self.base, "debian-13", {})
        detail.write_text("没有引用")
        with self.assertRaisesRegex(ValueError, "缺少使用边界"):
            render(self.base, "debian-13", {})

    def test_ubuntu_pack_verify_and_cross_product(self):
        ubuntu = SimpleNamespace(**runpy.run_path(str(IMAGE), init_globals={"DISTRO": "ubuntu-24.04"}))
        self.distro = ubuntu.DISTRO
        self.assertNotEqual(self.pack().returncode, 0)
        self.base = self.base / "candidate"
        self.fixture(ubuntu)
        status = self.root / "var/lib/dpkg/status"
        original = status.read_bytes()
        self.assertNotIn(b"chromium", original)
        self.assertFalse((self.root / "usr/bin/chromium").exists())
        wslg = self.root / ubuntu.WSLG_RESTART
        wslg.chmod(0o644)
        self.assertIn(ubuntu.WSLG_RESTART, self.pack().stderr)
        wslg.chmod(0o755)
        status.write_bytes(original.replace(b"libatomic1\n", b"other\n"))
        self.assertIn("libatomic1", self.pack().stderr)
        status.write_bytes(original)
        self.assertSuccessful(self.invoke("pack", "--rootfs", self.root, "--output", self.base / "{product}",
                                          "--version", "1.1"))
        self.assertSuccessful(self.invoke("verify", self.archive))
        sums = self.out / "files/SHA256SUMS.txt"
        self.assertIn("  files/ubuntu2404-agent.tar.gz\n", sums.read_text())
        self.assertBaseDelivery(self.out, "ubuntu2404-agent.tar.gz")
        wizard = (self.out / ubuntu.WINDOWS_SETUP).read_text(encoding="utf-8-sig")
        self.assertIn("ubuntu2404-agent", wizard)
        self.assertNotIn("debian13-agent", wizard)
        self.assertEqual((self.out / "files/packages.json").read_bytes(), (IMAGE.parent / "files/packages.json").read_bytes())
        other = self.base / "reused"
        entry = self.out / "请先阅读.md"
        expected_entry = entry.read_bytes()
        entry.unlink()
        self.assertIn("请先阅读.md", self.invoke("verify", self.archive).stderr)
        (self.out / "quick-start.md").write_bytes(b"obsolete")
        args = ("reuse", "--archive", self.archive, "--output", other, "--sha256")
        self.assertIn("可信摘要不符", self.invoke(*args, "0" * 64).stderr)
        self.assertFalse(other.exists())
        self.assertSuccessful(self.invoke(*args, image.digest(self.archive)))
        self.assertIn("输出目录必须不存在", self.invoke(*args, image.digest(self.archive)).stderr)
        self.assertSuccessful(self.invoke("verify", other / ubuntu.SPEC["archive"]))
        self.assertBaseDelivery(other, "ubuntu2404-agent.tar.gz")
        self.assertEqual((other / "请先阅读.md").read_bytes(), expected_entry)
        self.assertEqual((other / "files/SHA256SUMS.txt").read_bytes(), sums.read_bytes())
        script = (self.out / ubuntu.WINDOWS_SETUP).read_bytes()
        self.assertIn(b".ubuntu2404-upgrade-pending.json", script)
        self.assertIn(b"-d ubuntu2404-agent", script)
        with self.assertRaises(ValueError):
            UPGRADE["bound"](script)
        self.distro = "debian-13"
        self.assertIn("目标发行版", self.invoke("verify", self.archive).stderr)
        self.distro = ubuntu.DISTRO
        payload = self.out / UPGRADE["NAME"]
        old = image.digest(payload)
        payload.write_bytes(UPGRADE["build"]())
        sums.write_text(sums.read_text().replace(old, image.digest(payload)))
        self.assertIn("升级附件与源码不匹配", self.invoke("verify", self.archive).stderr)

    def test_ubuntu_base_does_not_require_two_msi(self):
        project = self.base / "project"
        shutil.copytree(IMAGE.parent, project, ignore=shutil.ignore_patterns(".tmp", ".git", "__pycache__"))
        manifest = project / "files/packages.json"
        old = manifest.read_bytes()
        data = json.loads(old)
        data["wsl"] = [entry for entry in data["wsl"] if entry["default"]]
        manifest.write_text(json.dumps(data))
        wizard = project / "Prepare-WSL.ps1"
        wizard.write_bytes(wizard.read_bytes().replace(hashlib.sha256(old).hexdigest().encode(),
                                                       image.digest(manifest).encode()))
        ubuntu = runpy.run_path(str(IMAGE), init_globals={"DISTRO": "ubuntu-24.04"})
        with patch.dict(ubuntu["delivery_files"].__globals__, HERE=project):
            result = json.loads(ubuntu["delivery_files"]()["files/packages.json"])
        self.assertEqual(result["wsl"], data["wsl"])
        self.assertEqual(result["winc"], data["winc"])
        windows = runpy.run_path(str(project / "lib/windows_assets.py"))
        with self.assertRaisesRegex(ValueError, "恰好两个"):
            windows["manifest"]("ubuntu-24.04")

    def test_ubuntu_base_rejects_malformed_portable(self):
        project = self.base / "project"
        shutil.copytree(IMAGE.parent, project, ignore=shutil.ignore_patterns(".tmp", ".git", "__pycache__"))
        manifest = project / "files/packages.json"
        wizard = project / "Prepare-WSL.ps1"
        original = wizard.read_bytes()
        pin = image.digest(manifest).encode()
        data = json.loads(manifest.read_bytes())
        ubuntu = runpy.run_path(str(IMAGE), init_globals={"DISTRO": "ubuntu-24.04"})
        for invalid in (None, {"fileName": "../winc.zip"}):
            data["winc"] = invalid
            manifest.write_text(json.dumps(data))
            wizard.write_bytes(original.replace(pin, image.digest(manifest).encode()))
            with patch.dict(ubuntu["delivery_files"].__globals__, HERE=project):
                with self.assertRaisesRegex(ValueError, "Winc 便携 ZIP 文件名无效"):
                    ubuntu["delivery_files"]()

    def test_ubuntu_tool_and_license_pins(self):
        self.assertEqual(image.TOOL_FILES, {})
        ubuntu = SimpleNamespace(**runpy.run_path(str(IMAGE), init_globals={"DISTRO": "ubuntu-24.04"}))
        self.base = self.base / "tools"
        self.fixture(ubuntu)
        for name in ("usr/bin/just", "usr/bin/dust", "usr/share/doc/dust/LICENSE"):
            self.put(name, b"changed")
            self.assertIn("Ubuntu 工具 制品摘要不符", self.pack().stderr)
            self.put(name, b"fixture\n")
        (self.root / "usr/share/doc/just/LICENSE").unlink()
        self.assertIn("usr/share/doc/just/LICENSE", self.pack().stderr)

    def test_reject_wrong_os_and_mixed_markers(self):
        status = self.root / "var/lib/dpkg/status"
        original = status.read_bytes()
        status.write_bytes(original.replace(b"amd64", b"arm64"))
        self.assertIn("amd64", self.pack().stderr)
        status.write_bytes(original)
        self.put("etc/ubuntu2404-agent-image", "ubuntu2404-agent-v1\n")
        self.assertIn("ubuntu2404-agent-image", self.pack().stderr)
        (self.root / "etc/ubuntu2404-agent-image").unlink()
        self.put("usr/lib/os-release", "ID=ubuntu\nVERSION_ID=24.04\nVERSION_CODENAME=noble\n")
        self.assertIn("os-release", self.pack().stderr)

    def test_dns_requires_matching_product_config(self):
        config = self.root / f"etc/{image.SLUG}-dnsmasq.conf"
        config.write_text("wrong\n")
        self.assertIn(config.name, self.pack().stderr)
        config.rename(self.root / "etc/ubuntu2404-agent-dnsmasq.conf")
        self.assertIn(config.name, self.pack().stderr)

    def test_requires_empty_agent_linger_marker(self):
        marker = self.root / image.LINGER
        marker.unlink()
        self.assertIn(image.LINGER, self.pack().stderr)
        marker.write_text("invalid")
        marker.chmod(0o644)
        self.assertIn(image.LINGER, self.pack().stderr)

    def test_pack_and_verify_excludes_transient_data(self):
        self.put("var/log/logfile", "private")
        self.put("home/agent/.zsh_history", "history")
        self.assertSuccessful(self.pack())
        self.assertSuccessful(self.invoke("verify", self.archive))
        with tarfile.open(self.archive) as archive:
            names = archive.getnames()
        self.assertNotIn("./var/log/logfile", names)
        self.assertNotIn("./home/agent/.zsh_history", names)
        self.assertTrue((self.root / "home/agent/.zsh_history").exists())
        self.assertBaseDelivery(self.out, "debian13-agent.tar.gz")
        self.assertEqual((self.out / "Prepare-WSL.bat").read_bytes(), (IMAGE.parent / "Prepare-WSL.bat").read_bytes())
        ordered = ("files/debian13-agent.tar.gz", "Prepare-WSL.ps1", "files/packages.json",
                   "files/upgrade-commands.py", "Prepare-WSL.bat")
        self.assertEqual((self.out / "files/SHA256SUMS.txt").read_text().splitlines(),
                         [f"{image.digest(self.out / name)}  {name}" for name in ordered])
        detail = self.out / "files/发行版说明.md"
        ubuntu = runpy.run_path(str(IMAGE), init_globals={"DISTRO": "ubuntu-24.04"})
        detail.write_bytes(ubuntu["delivery_files"]()["files/发行版说明.md"])
        self.assertIn("发行版说明.md", self.invoke("verify", self.archive).stderr)
        detail.unlink()
        self.assertIn("发行版说明.md", self.invoke("verify", self.archive).stderr)
        # 只有快速开始的旧交付，不能凭缺件自动绕过当前包文档验收。
        (self.out / "请先阅读.md").unlink()
        (self.out / "files/常见问题与排障.md").unlink()
        self.assertIn("请先阅读.md", self.invoke("verify", self.archive).stderr)
        self.assertNotEqual(self.pack().returncode, 0)

    def test_refuses_preinitialized_copy_and_cleans_workspace(self):
        self.put("home/agent/.config/magpie-windows-web/web-key", "existing")
        result = self.pack()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("运行状态", result.stderr)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.base.iterdir()), [self.root])

    def test_rejects_chezmoi_drift_git_and_extra_files(self):
        for name in (".git/config", "private_token", "dot_zshrc"):
            self.put(image.SOURCE + name, "unexpected")
            self.assertNotEqual(self.pack().returncode, 0)
            (self.root / image.SOURCE / name).unlink()
            if name.startswith(".git/"):
                (self.root / image.SOURCE / ".git").rmdir()

    def test_no_personal_zsh_in_image(self):
        target = image.AGENT + ".config/zsh/99.local.sh"
        self.assertNotIn(target, image.TEAM_FILES)
        self.assertNotIn(image.SOURCE + "dot_config/zsh/99.local.sh", image.TEAM_FILES)
        self.put(target, "personal")
        self.assertNotEqual(self.pack().returncode, 0)
        self.assertEqual((self.root / target).read_text(), "personal")

    def test_rejects_changed_chezmoi_binary(self):
        self.put(image.TEAM["CHEZ"], "changed")
        self.assertIn("chezmoi 制品摘要不符", self.pack().stderr)

    def test_optional_inputs_follow_component_lock(self):
        prefix = "usr/local/share/debian13-agent/optional/"
        component_lock = json.loads(image.TEAM["LOCK"].read_bytes())
        packages = component_lock["packages"]
        expected = {prefix + name: packages[key][field] for name, key, field in (
            ("codex", "codex", "sha256"), ("mihomo", "mihomo", "sha256"),
            ("zashboard.zip", "zashboard", "sha256"),
            ("agy_cli_linux_x64.tar.gz", "agy", "download_sha256"),
        )}
        for package in packages.values():
            for name, spec in package.get("licenses", {}).items():
                expected[prefix + "licenses/" + name] = spec["sha256"]
        self.assertEqual(len(expected), 10)
        for name, spec in component_lock["clash_assets"].items():
            expected[prefix + name] = spec["sha256"]
        self.assertEqual(image.OPTIONAL_FILES, expected)

        inputs = self.root / prefix
        (inputs / "SHA256SUMS.txt").write_text("ignored")
        (inputs / "chezmoi").write_bytes(b"fixture")
        packages["chezmoi"]["sha256"] = hashlib.sha256(b"fixture").hexdigest()
        lock = self.base / "components.lock.json"
        for key, package in packages.items():
            if key != "chezmoi":
                leaf = {"agy": "agy_cli_linux_x64.tar.gz", "zashboard": "zashboard.zip"}.get(key, key)
                field = "download_sha256" if key == "agy" else "sha256"
                package[field] = hashlib.sha256((inputs / leaf).read_bytes()).hexdigest()
            for name, spec in package.get("licenses", {}).items():
                spec["sha256"] = hashlib.sha256((inputs / "licenses" / name).read_bytes()).hexdigest()
        for name, spec in component_lock["clash_assets"].items():
            spec["sha256"] = hashlib.sha256((inputs / name).read_bytes()).hexdigest()
        lock.write_text(json.dumps(component_lock))
        installation = image.TEAM["installation"]
        with patch.dict(installation.__globals__, LOCK=lock):
            items = installation(inputs)
            self.assertEqual({k: v for k, v in items.items() if k.startswith(prefix)},
                             {k: (self.root / k, 0o644, 0) for k in expected})
            (inputs / "codex").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "摘要不符.*codex"):
                installation(inputs)
            (inputs / "codex").unlink()
            (inputs / "codex").symlink_to("mihomo")
            with self.assertRaisesRegex(ValueError, "普通制品.*codex"):
                installation(inputs)

    def test_rejects_optional_drift_and_installed_modes(self):
        root = self.root / image.TEAM["OPTIONAL"]
        (root / "codex").chmod(0o755)
        self.assertIn("权限不符", self.pack().stderr)
        (root / "codex").chmod(0o644)
        (root / "agy_cli_linux_x64.tar.gz").write_bytes(b"changed")
        self.assertIn("离线附件摘要不符", self.pack().stderr)
        (root / "agy_cli_linux_x64.tar.gz").unlink()
        self.assertIn("缺少离线附件", self.pack().stderr)
        (root / "licenses/chezmoi.LICENSE").write_bytes(b"changed")
        self.assertIn("离线附件摘要不符", self.pack().stderr)

    def test_refuses_password_hash(self):
        self.put("etc/shadow", "root:!:21000::::::\nagent:unexpected:0::::::\n")
        self.assertIn("密码", self.pack().stderr)
        self.assertFalse(self.out.exists())

    def test_refuses_ssh_host_key_and_root_netrc(self):
        for name, expected in (("root/.netrc", ".netrc"), ("etc/ssh/ssh_host_ed25519_key", "SSH 主机密钥")):
            with self.subTest(name=name):
                self.put(name, "fixture private data")
                self.assertIn(expected, self.pack().stderr)
                self.assertFalse(self.out.exists())
                (self.root / name).unlink()

    def test_refuses_missing_executable(self):
        (self.root / "usr/bin/zsh").unlink()
        self.assertIn("缺少必要文件：usr/bin/zsh", self.pack().stderr)

    def test_requires_just_and_managed_instance_recipes(self):
        relative = ".config/just/justfile"
        data = (IMAGE.parent / "assets/base/instance.just").read_bytes()
        system = "usr/local/share/debian13-agent/instance.just"
        self.assertEqual(image.TEAM_FILES[system], (data, 0o644, 0))
        router = image.TEAM["diagnostics"]().encode() + (IMAGE.parent / "assets/setup/instance_commands.py").read_bytes()
        self.assertEqual(image.TEAM_FILES["usr/local/lib/debian13-agent/instance_commands.py"], (router, 0o644, 0))
        (self.root / system).chmod(0o664)
        self.assertIn(system, self.pack().stderr)
        (self.root / system).chmod(0o644)
        for name in (image.AGENT + relative, image.SOURCE + "dot_config/just/justfile"):
            self.assertEqual(image.TEAM_FILES[name], (data, 0o644, 1000))
        self.put(image.AGENT + relative, "modified:\n")
        self.assertIn(image.AGENT + relative, self.pack().stderr)
        (self.root / "usr/bin/just").unlink()
        self.assertIn("缺少必要文件：usr/bin/just", self.pack().stderr)

    def test_staging_checks_navigation_as_agent_without_running_actions(self):
        check = image.TEAM["check_instance_navigation"]
        with patch("subprocess.run") as run:
            run.return_value.stdout = "just -g list\njust -g passwd magpie show\njust -g memory status"
            check()
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ["/usr/bin/just", "--no-dotenv", "-g"],
                ["/usr/bin/just", "--no-dotenv", "-g", "passwd", "magpie"],
                ["/usr/bin/just", "--no-dotenv", "-g", "memory"]])
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["user"], 1000)
                self.assertEqual(call.kwargs["group"], 1000)
                self.assertEqual(call.kwargs["extra_groups"], ())
                self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            run.return_value.stdout = "just -g list"
            with self.assertRaisesRegex(RuntimeError, "命令导航"):
                check()

    @unittest.skipUnless(shutil.which("just"), "需要 just 才能验证全局命令解析")
    def test_global_just_ignores_project_and_only_forwards_to_existing_tools(self):
        home = self.root / image.AGENT
        project = home / "project"
        project.mkdir()
        (project / "justfile").write_text("services:\n    @echo project\n")
        env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}

        def dry_run(*args):
            # 仅解析配方，绝不执行改密、服务或订阅命令。
            result = subprocess.run(["just", "--dry-run", *args], cwd=project, env=env,
                                    text=True, capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
            self.assertSuccessful(result)
            return result.stderr.strip()

        self.assertEqual(dry_run("services"), "echo project")
        self.assertEqual(dry_run("-g"), "exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py")
        for recipe, expected in {
            "services": "/usr/local/bin/debian13-agent-help --services",
            "setup": "/usr/local/bin/debian13-agent-setup",
            "paseo-password": "/home/agent/.local/bin/paseo-password --change",
            "magpie-key": "/home/agent/.local/bin/magpie-password --change",
            "agent-password": "/usr/bin/passwd agent",
            "root-password": "/usr/bin/sudo /usr/bin/passwd root",
            "zashboard-reset": "/usr/local/bin/clash secret --reset",
        }.items():
            self.assertEqual(dry_run("-g", recipe), expected)
        self.assertIn('clash add --name "$1"', dry_run("-g", "sub-add"))
        self.assertEqual(dry_run("-g", "sub-use", "工作"), '/usr/local/bin/clash use "$1"')

    def test_requires_original_wslg_restart(self):
        path = self.root / "usr/local/bin/wslg-restart"
        path.chmod(0o775)
        self.assertIn(image.WSLG_RESTART, self.pack().stderr)
        path.chmod(0o755)
        path.write_bytes(b"!" + path.read_bytes()[1:])
        self.assertIn("WSLg 脚本偏离源码", self.pack().stderr)
        path.unlink()
        self.assertIn("缺少必要文件：" + image.WSLG_RESTART, self.pack().stderr)

    def test_windows_binding_is_runtime_only(self):
        root = self.root / image.WINDOWS_ROOT
        root.symlink_to("/offline/d/Windows")
        self.assertIn(image.WINDOWS_ROOT, self.pack().stderr)
        root.unlink()
        proof = root.with_name(f".{root.name}.123")
        proof.symlink_to("/offline/d/Windows")
        self.assertIn("Windows 绑定状态", self.pack().stderr)
        proof.unlink()
        helper = self.root / image.WINDOWS_BIND
        helper.chmod(0o777)
        self.assertIn(image.WINDOWS_BIND, self.pack().stderr)
        helper.write_text("changed")
        self.assertIn("绑定脚本", self.pack().stderr)
        helper.unlink()
        self.assertIn(image.WINDOWS_BIND, self.pack().stderr)

    def test_requires_exact_windows_links(self):
        link = self.root / "usr/local/bin/wsl.exe"
        link.unlink()
        self.assertIn("互操作入口清单", self.pack().stderr)
        link.write_text("not a link")
        self.assertIn("指定绝对软链接", self.pack().stderr)
        link.unlink()
        link.symlink_to("/offline/d/Windows/System32/wsl.exe")
        self.assertIn("指定绝对软链接", self.pack().stderr)
        link.unlink()
        link.symlink_to("/etc/debian13-agent-windows-root/System32/wsl.exe")
        link.with_name("extra.exe").symlink_to("/etc/debian13-agent-windows-root/extra.exe")
        self.assertIn("互操作入口清单", self.pack().stderr)

    def test_requires_interop_without_windows_path(self):
        path = self.root / "etc/wsl.conf"
        original = path.read_text()
        for key, replacement in (("enabled=true", "enabled=false"),
                                 ("appendWindowsPath=false", "appendWindowsPath=true"),
                                 ("appendWindowsPath=false", "")):
            path.write_text(original.replace(key, replacement))
            self.assertIn("互操作必须开启", self.pack().stderr)
        path.write_text(original)
        unit = self.root / image.UNIT_PATH / "magpie-windows-web.service"
        unit.write_text(unit.read_text().replace("/usr/bin:/bin", "/usr/bin:/bin:/offline/Windows"))
        self.assertIn("magpie-windows-web.service", self.pack().stderr)

    def test_rejects_wrong_init_owner(self):
        # 只改初始化入口的属主，避免其他文件的属主检查先失败。
        def metadata(item):
            item.uid = 1000 if item.name.removeprefix("./") == image.INIT else 0
            item.gid = 0
            return item

        self.archive.parent.mkdir(parents=True)
        with tarfile.open(self.archive, "w:gz") as archive:
            archive.add(self.root, arcname=".", filter=metadata)
        image.write_delivery(self.out)
        self.assertIn(image.INIT, self.invoke("verify", self.archive).stderr)

    def test_requires_secure_init_and_uninitialized_master(self):
        path = self.root / image.INIT
        self.assertIn("Lightpanda 文件类型、属主或权限不符", self.invoke(
            "pack", "--rootfs", self.root, "--output", self.out, "--version", "1.0", owner=1000).stderr)
        for mode in (0o644, 0o775, 0o4755):
            path.chmod(mode)
            self.assertIn(image.INIT, self.pack().stderr)
        path.unlink()
        self.assertIn(image.INIT, self.pack().stderr)
        self.put("etc/debian13-agent-initialized", "")
        self.assertIn("debian13-agent-initialized", self.pack().stderr)

    def test_requires_both_terminal_hooks_and_trusted_launcher(self):
        for name in image.SHELL_STARTUP:
            for wrong in (f"# /{image.TERMINAL}\n", HOOKS.replace(image.ROOT_INIT_HOOK, "just -g init"),
                          HOOKS.replace("$EUID == 0", "$EUID == 1000")):
                self.put(name, wrong)
                self.assertIn(name, self.pack().stderr)
            self.put(name, HOOKS)
        (self.root / image.TERMINAL).chmod(0o777)
        self.assertIn(image.TERMINAL, self.pack().stderr)
        for name in (image.TERMINAL, image.AGENT + ".local/lib/magpie-windows-web/bridge.py"):
            path = self.root / name
            path.chmod(0o755)
            original = path.read_bytes()
            path.write_bytes(b"!" + original[1:])
            self.assertIn(name, self.pack().stderr)
            path.write_bytes(original)

    def test_memory_slice_precedes_apps_and_has_no_instance_state(self):
        for unit in (*image.USER_UNITS, "debian13-agent-opencode.service"):
            name = image.UNIT_PATH + unit
            self.assertIn(b"[Service]\nSlice=agentapps.slice\n", image.TEAM_FILES[name][0])
        for unit in ("mihomo.service", "debian13-agent-proxy.service"):
            self.assertNotIn(b"Slice=agentapps.slice", image.TEAM_FILES[image.UNIT_PATH + unit][0])
        template = image.TEAM_FILES[image.UNIT_PATH + "agentapps.slice"]
        self.assertEqual(template, image.TEAM_FILES[image.SOURCE + "dot_config/systemd/user/agentapps.slice"])
        self.assertIn(b"MemoryHigh=60%\nMemorySwapMax=512M", template[0])
        self.assertNotIn(b"MemoryMax=", template[0])
        self.assertNotIn(b"ManagedOOM", template[0])
        generator = "etc/systemd/user-generators/60-debian13-agent-memory"
        for name in (generator, "usr/local/bin/debian13-agent-memory"):
            self.assertEqual(image.TEAM_FILES[name][1:], (0o755, 0))
        for name in ("memory_policy.py", "memory_report.py"):
            self.assertEqual(image.TEAM_FILES[image.TEAM["LIB"] + name][1:], (0o644, 0))
        (self.root / generator).chmod(0o644)
        self.assertIn(generator, self.pack().stderr)
        (self.root / generator).chmod(0o755)
        self.put(image.AGENT + ".config/debian13-agent/memory.json", "{}")
        self.assertIn("memory.json", self.pack().stderr)

    def test_factory_rejects_local_slice_and_service_overrides(self):
        for path in (image.UNIT_PATH + "paseo.service.d", "etc/systemd/user/agentapps.slice.d"):
            self.put(path + "/override.conf", "[Service]\nSlice=app.slice\n" if "paseo" in path else
                     "[Slice]\nMemoryHigh=99%\n")
            self.assertIn(path, self.pack().stderr)
            (self.root / path / "override.conf").unlink()
            (self.root / path).rmdir()

    def test_shared_service_is_dormant_and_pinned(self):
        for path in (".local/state/opencode/service.json", ".config/opencode/service.json",
                     ".config/opencode/plugins/paseo-managed-bridge",
                     ".config/systemd/user/default.target.wants/debian13-agent-opencode.service"):
            self.put(image.AGENT + path, "fixture")
            self.assertIn(path, self.pack().stderr)
            (self.root / image.AGENT / path).unlink()
        for path in ("usr/local/bin/debian13-agent-opencode", image.UNIT_PATH + "paseo.service",
                     image.UNIT_PATH + "debian13-agent-opencode.service"):
            self.put(path, "drift")
            self.assertIn(path, self.pack().stderr)
            (self.root / path).write_bytes(image.TEAM_FILES[path][0])

    def test_registry_must_not_include_credentials(self):
        self.put("home/agent/.npmrc", "registry=https://registry.npmmirror.com/\n_authToken=fixture\n")
        self.assertIn("软件源配置偏离模板", self.pack().stderr)

    def test_requires_only_disabled_local_better_paseo(self):
        config = self.root / "home/agent/.paseo/config.json"
        original = config.read_text()
        for key, value in (("pluginsEnabled", False), ("enabled", True), ("enabled", 0),
                           ("source", "git"), ("path", "/other"), ("extra", {"enabled": False})):
            with self.subTest(key=key, value=value):
                paseo = json.loads(original)
                if key == "pluginsEnabled":
                    paseo[key] = value
                elif key == "extra":
                    paseo["plugins"][key] = value
                else:
                    paseo["plugins"]["better-paseo"][key] = value
                config.write_text(json.dumps(paseo))
                self.assertIn("只预装并关闭固定的 Better Paseo 插件", self.pack().stderr)

    def test_better_paseo_metadata(self):
        for name, key, value, error in (
            (image.BETTER_PASEO_MANIFEST, "id", "other", "插件标识"),
            (image.BETTER_PASEO_MANIFEST, "requirements", {"paseo": ">=0.19.0"}, "兼容要求"),
            (image.BETTER_PASEO_PACKAGE, "name", "other", "包名"),
            (image.BETTER_PASEO_PACKAGE, "version", "1.10.0", "版本"),
            (image.BETTER_PASEO_PACKAGE, "license", "unknown", "许可"),
        ):
            with self.subTest(key=key):
                original = (self.root / name).read_text()
                self.put(name, json.dumps({**json.loads(original), key: value}))
                self.assertIn(error, self.pack().stderr)
                self.put(name, original)

    def test_better_paseo_runtime_files(self):
        for leaf in ("index.client.ts", "index.server.ts", "server/tasks-chunk.ts",
                     "server/highlight-worker-source.ts", "server/highlight-dependencies.ts", "server/locale-packs.ts",
                     "shared/highlight-rpc.ts", "shared/tasks-rpc.ts", "THIRD-PARTY-NOTICES.txt", "LICENSE"):
            with self.subTest(leaf=leaf):
                name = f"{image.BETTER_PASEO_DIR}/{leaf}"
                (self.root / name).unlink()
                self.assertIn(name, self.pack().stderr)
                self.put(name, "fixture\n")

    def test_better_paseo_tree_rejects_tampering(self):
        plugin = self.root / image.BETTER_PASEO_DIR
        for leaf in ("index.client.ts", "shared/update-check.ts", "paseo-plugin.json", "package.json"):
            with self.subTest(leaf=leaf):
                path = plugin / leaf
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                self.assertIn("Better Paseo 运行时摘要不符", self.pack().stderr)
                path.write_bytes(original)
        extra = plugin / "shared/extra.ts"
        extra.write_text("fixture")
        self.assertIn("Better Paseo 运行时摘要不符", self.pack().stderr)
        extra.unlink()
        (plugin / "shared/update-check.ts").unlink()
        self.assertIn("Better Paseo 运行时摘要不符", self.pack().stderr)

    def test_better_paseo_rejects_links_and_special_files(self):
        plugin = self.root / image.BETTER_PASEO_DIR
        path = plugin / "shared/update-check.ts"
        path.unlink()
        for kind in ("symlink", "hardlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    path.symlink_to("tasks-rpc.ts")
                elif kind == "hardlink":
                    path.hardlink_to(plugin / "shared/tasks-rpc.ts")
                else:
                    os.mkfifo(path)
                self.assertIn("Better Paseo 不允许链接或特殊文件", self.pack().stderr)
                path.unlink()

    def test_better_paseo_rejects_other_plugins_and_build_residue(self):
        for leaf in ("other", "better-paseo/node_modules", "better-paseo/server/node_modules",
                     "better-paseo/scripts", "better-paseo/package-lock.json", "better-paseo/index.client.tsx"):
            with self.subTest(leaf=leaf):
                path = self.root / image.PASEO_PLUGINS / leaf
                path.touch() if path.suffix else path.mkdir()
                self.assertIn("非预置 Paseo 插件或构建残留", self.pack().stderr)
                path.unlink() if path.is_file() else path.rmdir()

    def test_mcp_seeds_are_private_and_not_managed(self):
        defaults = json.loads(image.TEAM_FILES[image.TEAM["LIB"] + "defaults.json"][0])
        for name in (".config/magpie/library.json", ".config/opencode/opencode.json",
                     ".config/magpie/library/instructions.md", ".config/opencode/AGENTS.md"):
            self.assertEqual(image.TEAM_FILES[image.AGENT + name][1:], (0o600, 1000))
            self.assertNotIn(name, image.TEAM["TARGETS"])
            self.assertNotIn(name, defaults)
        library = json.loads((self.root / image.AGENT / ".config/magpie/library.json").read_bytes())
        self.assertIs(library["mcpHub"], True)
        instructions = (IMAGE.parent / "assets/apps/magpie-instructions.md").read_bytes()
        self.assertEqual((self.root / image.AGENT / ".config/magpie/library/instructions.md").read_bytes(),
                         instructions)
        self.assertNotIn("自建服务凭据", instructions.decode())
        self.assertEqual((self.root / image.AGENT / ".config/opencode/AGENTS.md").read_text(),
                         "<!-- magpie:begin · written by magpie from its Library -->\n"
                         + instructions.decode().strip() + "\n<!-- magpie:end -->\n")
        self.assertEqual(library["instructions"]["agents"], ["opencode"])
        catalog = json.loads(image.TEAM["SKILL_LOCK"].read_bytes())["skills"]
        names = sorted(name for name, spec in catalog.items() if spec["bundle"])
        self.assertEqual(library["skills"], [{"name": name, "agents": ["opencode"]} for name in names])
        self.assertEqual(library["applied"], {"opencode": {
            "mcp": ["magpie"], "instructions": True, "skills": names,
            "instrHash": hashlib.sha256(instructions.strip()).hexdigest()[:16],
        }})
        self.assertEqual(library["mcp"], [
            {"name": name, "transport": "http", "url": url, "agents": ["opencode"]}
            for name, url in (("context7", "https://mcp.context7.com/mcp"),
                              ("exa", "https://mcp.exa.ai/mcp"),
                              ("github", "https://api.githubcopilot.com/mcp/"))
        ])
        config = json.loads((self.root / image.AGENT / ".config/opencode/opencode.json").read_bytes())
        self.assertEqual(config, {"mcp": {"magpie": {
            "type": "remote", "url": "http://127.0.0.1:3426/mcp/magpie/hub/opencode", "enabled": True,
        }}})

    def test_rejects_personal_mcp_configuration(self):
        for name in ("magpie/library.json", "opencode/opencode.json"):
            path = self.root / image.AGENT / ".config" / name
            original = path.read_bytes()
            path.write_text(json.dumps({**json.loads(original), "token": "fixture"}))
            self.assertIn(name, self.pack().stderr)
            path.write_bytes(original)
            path.chmod(0o644)
            self.assertIn(name, self.pack().stderr)
            path.chmod(0o600)
        for name in ("magpie/library.json.bak", "opencode/opencode.jsonc"):
            path = self.root / image.AGENT / ".config" / name
            path.write_text("{}")
            self.assertIn(name, self.pack().stderr)
            path.unlink()

    def test_skill_archive_requires_digest_and_safe_members(self):
        directory = self.base / "magpie-skills"
        directory.mkdir()
        target = directory / "demo.tar.gz"
        spec = {"sha256": ""}
        with patch.dict(image.TEAM["SKILLS"], {"demo": spec}, clear=True):
            for leaf in ("bin/demo", "../escape", "/absolute", "link", "./SKILL.md"):
                with tarfile.open(target, "w:gz") as archive:
                    for name in ("SKILL.md", leaf):
                        entry = tarfile.TarInfo(name)
                        entry.mode = 0o6755
                        entry.size = 1
                        if name == "link":
                            entry.type = tarfile.SYMTYPE
                            entry.linkname = "/etc/passwd"
                            entry.size = 0
                        archive.addfile(entry, io.BytesIO(b"x"))
                spec["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
                if leaf == "bin/demo":
                    items = image.TEAM["skill_payload"](self.base)
                    self.assertEqual(items[image.TEAM["SKILL_ROOT"] + "demo/bin/demo"], (b"x", 0o755, 1000))
                    target.write_bytes(b"wrong")
                    with self.assertRaisesRegex(ValueError, "摘要"):
                        image.TEAM["skill_payload"](self.base)
                else:
                    with self.assertRaisesRegex(ValueError, "归档成员"):
                        image.TEAM["skill_payload"](self.base)

    def test_rejects_skill_drift_and_invalid_link(self):
        name, target = next(iter(image.SKILL_LINKS.items()))
        link = self.root / name
        link.unlink()
        self.assertIn("缺少 OpenCode 技能链接", self.pack().stderr)
        link.symlink_to("/tmp/personal")
        self.assertIn(name, self.pack().stderr)
        link.unlink()
        link.symlink_to(target)
        self.put(image.TEAM["SKILL_ROOT"] + "personal/SKILL.md", "private")
        self.assertIn("非预置技能", self.pack().stderr)
        (self.root / image.TEAM["SKILL_ROOT"] / "personal/SKILL.md").unlink()
        (self.root / image.TEAM["SKILL_ROOT"] / "personal").rmdir()
        self.put(target.lstrip("/") + "/SKILL.md", "changed")
        self.assertIn("技能或许可文件", self.pack().stderr)

    def test_requires_four_magpie_plugins_without_saved_sign_in(self):
        auth = self.root / "home/agent/.config/magpie/plugin-auth.json"
        self.put(str(auth.relative_to(self.root)), "{}")
        self.assertIn("plugin-auth.json", self.pack().stderr)
        auth.unlink()
        catalog = self.root / image.MAGPIE_CONFIG
        original = catalog.read_text()
        for value in (False, 1):
            config = json.loads(original)
            config["plugins"][0]["off"] = value
            catalog.write_text(json.dumps(config, indent=2) + "\n")
            self.assertIn("四个固定的本地插件", self.pack().stderr)
        catalog.write_text(json.dumps({"plugins": json.loads(original)["plugins"][:-1]}))
        self.assertIn("四个固定的本地插件", self.pack().stderr)
        catalog.write_text(original)
        (self.root / image.MAGPIE_DIR / "raccoon/LICENSE").unlink()
        self.assertIn("raccoon/LICENSE", self.pack().stderr)

    def test_magpie_rejects_unlisted_linked_missing_or_modified_files(self):
        trae = self.root / image.MAGPIE_DIR / "trae"
        extra = trae / "LICENSES/unlisted.txt"
        extra.write_text("extra")
        self.assertIn("unlisted.txt", self.pack().stderr)
        extra.unlink()
        notice = trae / "LICENSES/Apache-2.0.txt"
        notice.unlink()
        notice.symlink_to("../README.md")
        self.assertIn("Apache-2.0.txt", self.pack().stderr)
        notice.unlink()
        self.assertIn("Apache-2.0.txt", self.pack().stderr)
        notice.write_text("fixture")
        (trae / "v5template.json").write_text("{}")
        self.assertIn("Magpie 插件运行时摘要不符", self.pack().stderr)

    def test_refuses_symlink_marker(self):
        marker = self.root / image.MARKER
        outside = self.base / "marker"
        marker.rename(outside)
        marker.symlink_to(outside)
        self.assertNotEqual(self.pack().returncode, 0)
        self.assertFalse(self.out.exists())

    def test_verify_rejects_redirect_to_another_delivery(self):
        self.assertSuccessful(self.pack())
        alias = self.base / "other/files" / self.archive.name
        alias.parent.mkdir(parents=True)
        alias.symlink_to(self.archive)
        shutil.copyfile(self.archive.parent / "SHA256SUMS.txt", alias.parent / "SHA256SUMS.txt")
        self.assertIn("SHA-256 校验失败", self.invoke("verify", alias).stderr)

    def test_verify_checks_digest_before_archive(self):
        self.assertSuccessful(self.pack())
        self.archive.write_bytes(b"wrong")
        self.assertIn("SHA-256 校验失败", self.invoke("verify", self.archive).stderr)

    def test_windows_setup_is_delivered_separately_and_verified(self):
        self.assertSuccessful(self.pack())
        script = self.out / "Prepare-WSL.ps1"
        self.assertEqual(script.read_bytes(), (IMAGE.parent / script.name).read_bytes())
        self.assertTrue(script.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn("虚拟化", script.read_text(encoding="utf-8-sig"))
        packages = self.out / "files/packages.json"
        self.assertEqual(packages.read_bytes(), (IMAGE.parent / "files" / packages.name).read_bytes())
        packages.write_bytes(b"{}")
        self.assertIn("SHA-256 校验失败：packages.json", self.invoke("verify", self.archive).stderr)
        script.write_bytes(b"changed")
        self.assertIn("SHA-256 校验失败：Prepare-WSL.ps1", self.invoke("verify", self.archive).stderr)

    def test_upgrade_digests_and_legacy_delivery(self):
        self.assertSuccessful(self.pack())
        upgrade = self.out / "files/upgrade-commands.py"
        script = self.out / "Prepare-WSL.ps1"
        sums = self.out / "files/SHA256SUMS.txt"
        original = image.digest(upgrade)
        upgrade.write_bytes(b"tampered")
        self.assertIn("SHA-256 校验失败：upgrade-commands.py", self.invoke("verify", self.archive).stderr)
        sums.write_text(sums.read_text().replace(original, image.digest(upgrade)))
        self.assertIn("升级附件与源码不匹配", self.invoke("verify", self.archive).stderr)
        upgrade.unlink()
        sums.write_text("".join(line for line in sums.read_text().splitlines(True) if "upgrade-commands" not in line))
        self.assertIn("SHA-256 校验失败：upgrade-commands.py", self.invoke("verify", self.archive).stderr)
        old = image.digest(script)
        script.write_bytes(script.read_bytes().replace(b"$expectedUpgradeHash", b"$legacy"))
        sums.write_text(sums.read_text().replace(old, image.digest(script)))
        self.assertSuccessful(self.invoke("verify", self.archive))

    def test_bat_binding_and_legacy_delivery(self):
        self.assertSuccessful(self.pack())
        bat = self.out / "Prepare-WSL.bat"
        sums = self.out / "files/SHA256SUMS.txt"
        lines = sums.read_bytes().splitlines(keepends=True)

        def rejected():
            self.assertIn("SHA-256 校验失败：Prepare-WSL.bat", self.invoke("verify", self.archive).stderr)

        sums.write_bytes(b"".join(lines + lines[-1:]))
        rejected()
        sums.write_bytes(b"".join(lines))
        bat.write_bytes(b"modified")
        rejected()
        bat.unlink()
        rejected()
        bat.symlink_to(IMAGE.parent / bat.name)
        rejected()
        bat.unlink()
        sums.write_bytes(b"".join(lines[:-1]))
        self.assertSuccessful(self.invoke("verify", self.archive))
        bat.symlink_to("missing")
        rejected()
        bat.unlink()
        bat.write_bytes((IMAGE.parent / bat.name).read_bytes())
        rejected()

    def update_archive_hash(self):
        manifest = self.out / "files/SHA256SUMS.txt"
        lines = manifest.read_text().splitlines()
        lines[0] = f"{hashlib.sha256(self.archive.read_bytes()).hexdigest()}  files/{self.archive.name}"
        manifest.write_text("\n".join(lines) + "\n")

    def test_verify_rejects_escaping_archive_path(self):
        self.assertSuccessful(self.pack())
        with tarfile.open(self.archive, "w:gz") as archive:
            member = tarfile.TarInfo("../escape")
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
        self.update_archive_hash()
        self.assertIn("不安全的成员路径", self.invoke("verify", self.archive).stderr)

    def test_verify_rejects_truncated_gzip_even_if_digest_matches(self):
        self.assertSuccessful(self.pack())
        blob = self.archive.read_bytes()[:-8]
        self.archive.write_bytes(blob)
        self.update_archive_hash()
        result = self.invoke("verify", self.archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OK 1/2", result.stdout)
        self.assertNotIn("OK 2/2", result.stdout)


if __name__ == "__main__":
    unittest.main()
