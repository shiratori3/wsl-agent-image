"""镜像应用选材；版本、来源和摘要仍由各自的锁管理。"""

import json
import sys


def plan(profile):
    if profile not in ("core", "agent", "full"):
        raise ValueError(f"未知镜像档位：{profile}")
    roles = {"mise", "node", "pnpm", "bun", "uv", "lightpanda", "gitstatusd", "zinit", "p10k", "licenses"}
    packages = {"chezmoi"}
    if profile in ("agent", "full"):
        roles.update(("opencode", "rtk"))
        packages.add("codex")
    if profile == "full":
        roles.update(("node-dsh", "npm-apps", "better-paseo", "magpie", "magpie-plugins", "models"))
        packages.update(("agy", "mihomo", "zashboard"))
    return {"profile": profile, "roles": roles, "packages": packages}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("用法：profiles.py core|agent|full")
    try:
        print(json.dumps(plan(sys.argv[1]), default=sorted, sort_keys=True))
    except ValueError as exc:
        sys.exit(str(exc))
