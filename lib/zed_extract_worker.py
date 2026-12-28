"""仅在断网沙箱内读取原始路径；标准输出逐项记录本轮创建的目录和文件。"""

import hashlib
import json
import os
from pathlib import Path
import resource
import stat
import sys


OUT = Path("/out")
TREES = {"{app}": "{app}", "{code:GetInstallDir}": "{code_GetInstallDir}"}
TERMS = "licenses/Zed-Terms.rtf"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(rel, data, expected):
    require(digest(data) == expected, f"提取内容摘要不匹配：{rel}")
    path = OUT / rel
    parent = OUT
    for part in Path(rel).parent.parts:
        parent /= part
        if not parent.exists():
            parent.mkdir()
            print(json.dumps([str(parent.relative_to(OUT)), parent.lstat().st_ino, None, None]), flush=True)
        require(stat.S_ISDIR(parent.lstat().st_mode), f"非普通目录：{parent}")
    with path.open("xb") as stream:
        inode = os.fstat(stream.fileno()).st_ino
        require(stream.write(data) == len(data), f"提取写入不完整：{path}")
        stream.flush()
        os.fsync(stream.fileno())
    print(json.dumps([rel, inode, len(data), expected]), flush=True)


def unpack(archive, expected):
    require((6, 4, 3) <= archive.version < (6, 4, 4) and len(archive.files) == 10,
            "Inno 版本或文件数量变化，须重新审核")
    print(f"Inno {archive.version}", file=sys.stderr, flush=True)
    for name in ("README.md", "Start-Zed.cmd", "licenses/Apache-2.0.txt", "licenses/GPL-3.txt"):
        del expected[name]
    languages = archive.setup_info.Languages
    english, = [lang for lang in languages if lang.Name == "english"]
    rtf = english.LicenseText.encode("latin1")
    require(rtf.startswith(b"{\\rtf") and all(lang.LicenseText == english.LicenseText for lang in languages),
            "内嵌许可格式或多语言文本不一致")
    plans = []
    seen = {TERMS}
    for member in archive.files:
        dest = member.setup.Destination.replace("\\", "/")
        tree, name = dest.split("/", 1)
        require(not member.dupe and not member.encrypted and member.checksum_type.name == "SHA256"
                and member.path == "data/" + dest and tree in TREES and name in expected and name not in seen
                and not set(name.split("/")) & {"", ".", ".."} and ":" not in name
                and bytes(member.checksum).hex() == expected[name], f"未绑定的 Inno 成员或摘要：{dest}")
        seen.add(name)
        plans.append((member, archive.extractor(member), name, TREES[tree] + "/" + name))
    require(seen == set(expected), "Inno 成员与清单不一致")
    write("embedded/englishLicense.rtf", rtf, expected[TERMS])
    for member, extract, name, rel in plans:
        content = archive.check_file(member, extract())
        require(len(content) == member.size, f"提取长度变化：{rel}")
        write(rel, content, expected[name])
        del content


def main():
    require(sys.platform == "linux" and os.environ["TEMP"] == os.environ["TMP"] == str(OUT)
            and not list(OUT.iterdir()), "沙箱临时目录核验失败")
    print(f"子进程 TEMP/TMP={OUT}", file=sys.stderr, flush=True)
    resource.setrlimit(resource.RLIMIT_AS, (1800 << 20, 1800 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (240, 250))
    sys.path.insert(0, "/tool")
    from refinery.lib.inno.archive import InnoArchive

    class StaticArchive(InnoArchive):
        def expand_constants(self, text):
            return text

        @property
        def emulator(self):
            raise RuntimeError("不允许安装脚本模拟")

    lock = json.load(sys.stdin)
    raw = bytearray(Path("/input").read_bytes())
    require(digest(raw) == lock["sha256"], "沙箱内安装包 SHA-256 不匹配")
    unpack(StaticArchive(raw), lock["portable"]["files"])
    require(not any(name.startswith("refinery.lib.inno.emulat") for name in sys.modules),
            "不允许加载安装脚本模拟器")


if __name__ == "__main__":
    main()
