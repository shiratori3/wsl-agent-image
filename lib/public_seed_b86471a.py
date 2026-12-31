"""只为已登记的 b86471a 种子复算历史配方，不用于生成新投影或登记。"""

import json
from pathlib import Path
import runpy


LIB = Path(__file__).resolve().parent
REVIEW = LIB.parent / "docs/maintainers/audit/debian-core-b86471a.json"

# 原配方的 bundles() 只保留提交集合，另按 b86471a:assets/apps/provision.py 绑定角色。
COMMITS = {
    "zinit": "8682ebe560c5c88c0f30e266fc4a6770b06bba77",
    "p10k": "35833ea15f14b71dbcebc7e54c104d8d56ca5268",
}

# 来自 git show b86471acf4c56ba95e8667a50e2bef62ded7a99b:<路径> | sha256sum。
# 仅在历史复算时还原共享文件摘要。组件锁另须通过下方的完整 Core 投影检查。
SHARED = {
    "components.lock.json": "9f97e579ab0569904487ed500da9d461930495fef4e92118e8f23cf1fa9c073f",
    "assets/apps/provision.py": "561477a90000fcc0f93b7e3e4e200b3d38279165018908eaf6ac059003a0ddd3",
    "assets/apps/magpie-plugins.lock.json": "25b491ec0c58c1ff59d02488a8370b7b47f28c3f904bc13601cd8bfb7f8eb080",
    "lib/app_inputs.py": "944dd33a167047873b762490292c701464ac80f0878a8b6fdc2060082616d40e",
    "image.py": "3302ce9e18efa984b7091286fe3b66e0200915b273951c539663faed879c55cd",
    "lib/team.py": "9a93f2ddc106b1187fe6cdf3e85bc688642c5d153224156db2729d4382db14e3",
}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("组件锁存在重复键")
    return result


def _check_components(digest):
    # 从 b86471a 的 packages 仅剔除当时明确属于选装的四项，再用 native_plan.digest 固定。
    lock = json.loads((LIB.parent / "components.lock.json").read_bytes(), object_pairs_hook=_unique)
    if (not isinstance(lock, dict) or set(lock) != {"packages", "clash_assets"}
            or not isinstance(lock["packages"], dict) or not isinstance(lock["clash_assets"], dict)):
        raise ValueError("历史 Core 组件锁结构不符")
    optional = {"agy", "codex", "mihomo", "zashboard"}
    core = {key: value for key, value in lock["packages"].items() if key not in optional}
    if digest(core) != "6457ddc9cc4d173d060ce9e8047b18362e28da4a4f709378fa1cf23f01578f19":
        raise ValueError("历史 Core 组件锁不符")


def _historical_baseline(baseline, sha, hashes):
    """只逆转审定的 Ubuntu 冷解包分支，不改变新构建的基线身份。"""
    current = "97504ecce7cacc6e856cf402ff8432b7bf9e0a6d9621eec21e30188ec70e0034"
    original = "ddc58a64e1449e6b3305d584893e68c785b65993b3f3bc5fdfbfae33e1c5741c"
    if hashes(("build.sh",))["build.sh"] != current:
        raise ValueError("build.sh 不匹配已审定的冷解包变更")
    script = (LIB.parent / "build.sh").read_bytes()
    branch = b"""      if [[ $AGENT_DISTRO == ubuntu-24.04 ]]; then
        extract_rootfs "$workspace/base.tar" "$stage" --xattrs --xattrs-include=security.capability
      else
        extract_rootfs "$workspace/base.tar" "$stage"
      fi
"""
    old = b'      extract_rootfs "$workspace/base.tar" "$stage"\n'
    if script.count(branch) != 1 or sha(script.replace(branch, old, 1)) != original:
        raise ValueError("无法精确还原 b86471a 的 build.sh")
    raw = baseline["manifest"]("debian-13", "0" * 64)
    key = b'"build.sh": "' + current.encode() + b'"'
    if raw.count(key) != 1:
        raise ValueError("基线未绑定审定的 build.sh")
    return raw.replace(key, b'"build.sh": "' + original.encode() + b'"', 1)


def verify(record, projection):
    """依照原 public_projection.docker_recipe 和 recipe 的字段逐项复算。"""
    plan, build = projection["PLAN"], projection["BUILD"]
    sha, digest, hashes = build["sha"], plan["digest"], plan["source_hashes"]
    raw = REVIEW.read_bytes()
    if sha(raw) != record["review_sha256"]:
        raise ValueError("历史种子审核文件摘要不符")
    review = json.loads(raw)
    if review["record"] != {k: v for k, v in record.items() if k != "review_sha256"}:
        raise ValueError("历史种子审核记录与登记不符")

    inputs = runpy.run_path(str(LIB / "native_inputs.py"))
    baseline = runpy.run_path(str(LIB / "baseline.py"))
    builder = runpy.run_path(str(LIB / "mkosi_core.py"))
    if builder["BUILDER"]["app"].COMMITS != COMMITS:
        raise ValueError("历史 Core Git 提交角色与原始映射不符")
    templates = builder["SOURCES"]
    files = templates + plan["CORE"] + (
        "lib/reproduce.sh", "lib/reproduce.py", "lib/system.lock", "lib/delivery_docs.py",
        "lib/upgrade_payload.py", "lib/system-cache.sh", "lib/native_inputs.py",
    )
    sources = hashes(files)
    _check_components(digest)
    core = digest({
        "backend": "docker-locked", "stage": "core", "distro": "debian-13", "architecture": "amd64",
        "baseline": sha(_historical_baseline(baseline, sha, hashes)),
        "sources": sources | SHARED, "system": inputs["inventory"]("baseline"),
        "apps": inputs["inventory"]("core"), "bundles": inputs["bundles"](),
    })
    formal = dict(format="wsl-agent-docker-core-v1", backend="docker-locked", stage="core",
                  distro="debian-13", recipe=core, system_lock_sha256=inputs["SYSTEM_SHA256"],
                  archive_sha256=build["pin"](record["result"]["archive_sha256"]))
    if formal != record["result"]:
        raise ValueError("历史 Docker Core 结果与登记不符")

    notices = {k: sha(v) for k, v in projection["notices"]().items()}
    if notices != review["docker_notices_sha256"]:
        raise ValueError("历史 Docker 许可与审核记录不符")
    projected = digest({
        "format": projection["MARKER"], "backend": formal["backend"], "core": core,
        "sources": hashes(("lib/public_projection.py", "lib/docker_notices.py",
                           "lib/archive_tree.py", "lib/archive_backend.py")),
        "checks": hashes(("lib/mkosi_build.py", "lib/native_plan.py")), "notices": notices,
    })
    if projected != review["projection_sha256"]:
        raise ValueError("历史种子投影与审核记录不符")
    return projected
