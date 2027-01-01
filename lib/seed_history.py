"""仅供历史 Core 消费端复算迁移前的系统清单，不参与新种子生成。"""

import hashlib
from pathlib import Path


# af74d0bf 与 f7d8df5 的两文件相同；Winc 迁移仅改两行 Windows 帮助和一行附件注释。
PREVIOUS_BUILD = "97504ecce7cacc6e856cf402ff8432b7bf9e0a6d9621eec21e30188ec70e0034"
WINC_SOURCES = {
    "build.sh": (
        "bc4d84ce6545d5c8e73f36d3dc2c5c3fed09eb570729daa2341e78ff980cbd27",
        PREVIOUS_BUILD,
    ),
    "lib/targets.py": (
        "7ead456bf87a0ac527d385ee8ac63d1275b5a36b43f4d05213bf3fc67c6cb593",
        "504f29490eac8874631228807d3e6ca95d5a6df6c855b5a16fa1d41eb44e7f4b",
    ),
}


def previous_manifest(distro, archive_sha, baseline):
    root = Path(__file__).resolve().parents[1]
    for name, (current, _) in WINC_SOURCES.items():
        path = root / name
        if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1
                or hashlib.sha256(path.read_bytes()).hexdigest() != current):
            raise ValueError(f"{name} 不匹配已审定的 Winc 变更")
    raw = baseline["manifest"](distro, archive_sha)
    for name, (current, previous) in WINC_SOURCES.items():
        key = f'"{name}": "{current}"'.encode()
        if raw.count(key) != 1:
            raise ValueError(f"基线未绑定审定的 {name}")
        raw = raw.replace(key, f'"{name}": "{previous}"'.encode(), 1)
    return raw
