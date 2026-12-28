"""在已校验的官方历史上追加当前项目的模板差异，不查询 Git。"""

import hashlib
import json
from pathlib import Path
import runpy
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
TEAM = runpy.run_path(str(PROJECT / "lib/team.py"))
BASELINE = PROJECT / "assets/setup/official-templates.json"
SOURCES = {
    "dot_config/just/justfile": "base/instance.just",
    "dot_config/systemd/user/paseo.service": "apps/paseo.service",
    "dot_config/systemd/user/magpie-windows-web.service": "apps/magpie-windows-web.service",
    "dot_config/systemd/user/agentapps.slice": "setup/agentapps.slice",
    "dot_config/systemd/user/debian13-agent-opencode.service": "apps/debian13-agent-opencode.service",
}
HISTORY = TEAM["HISTORY"]
ZSH = {key: "base/" + key[4:].removeprefix("config/") for key in sorted(HISTORY["_OFFICIAL_ZSH"])}


def _read(filename):
    path = PROJECT / "assets" / filename
    if not path.is_file() or path.resolve() != path:
        raise ValueError("当前模板不是项目内的普通文件")
    return path.read_bytes()


def export():
    raw = TEAM["checked_history"]()
    document = json.loads(raw)
    history = document["versions"]
    previous = {}
    for _, delta in history:
        previous.update({key: "".join(lines).encode() for key, lines in delta.items()})
    sources = SOURCES | ZSH
    if previous.keys() != sources.keys():
        raise ValueError("官方历史末版与模板白名单不一致")
    changes = {}
    for key, filename in sources.items():
        data = _read(filename)
        if previous[key] != data:
            changes[key] = data.decode("utf-8").splitlines(keepends=True)
    if not changes:
        return raw
    # 保留父版本和精确差异派生的标识；旧版 Zsh 基线不参与追加。
    material = json.dumps([history[-1][0], changes], sort_keys=True, separators=(",", ":")).encode()
    history.append([hashlib.sha256(material).hexdigest()[:40], changes])
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode()


if __name__ == "__main__":
    if BASELINE.resolve() != BASELINE:
        raise ValueError("官方历史不是项目内的普通文件")
    data = export()
    if data != BASELINE.read_bytes():
        # 独立副本不能从旧提交重建基线，写完后再原子替换。
        with tempfile.TemporaryDirectory(dir=BASELINE.parent) as directory:
            staged = Path(directory) / BASELINE.name
            staged.write_bytes(data)
            staged.replace(BASELINE)
