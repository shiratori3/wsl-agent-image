"""build.sh 的无特权构建阶段；上游版本、摘要和 npm 锁全部来自源码。"""

import json
import os
from pathlib import Path
import runpy
import shutil
import sys


PROJECT = Path(__file__).resolve().parents[1]
COMPONENTS = runpy.run_path(str(PROJECT / "prepare_components.py"))
TARGETS = runpy.run_path(str(PROJECT / "lib/targets.py"))


def obtain(cache, name, url, digest):
    cache.mkdir(parents=True, exist_ok=True)
    return COMPONENTS["obtain"](cache, name, url, digest, False)


def locked_target(distro):
    missing = TARGETS["blockers"](distro)
    if missing:
        raise ValueError("；".join(missing))
    return TARGETS["target"](distro)


def system(inputs, cache, distro="debian-13"):
    spec = locked_target(distro)
    target = inputs / "system"
    target.mkdir()
    key = obtain(cache, "docker.asc", f"https://download.docker.com/linux/{spec['id']}/gpg", spec["docker_key"])
    shutil.copyfile(key, target / "docker.asc")
    for line in TARGETS["system_lock"](distro):
        name, version, _, _, digest, url = line.split()
        if digest == "-":
            continue  # 由已锁定的官方基础归档提供。
        print(f"  {name}={version}", flush=True)
        deb = obtain(cache, digest + ".deb", url, digest)
        shutil.copyfile(deb, target / (name + ".deb"))
    if distro == "ubuntu-24.04":
        runpy.run_path(str(PROJECT / "lib/noble_tools.py"))["prepare"](inputs, cache.parent / "tools", obtain)


def build(work, cache, base, digest, distro="debian-13"):
    spec = locked_target(distro)
    if distro == "ubuntu-24.04" and (base, digest) != (TARGETS["NOBLE_BASE"], TARGETS["NOBLE_SHA256"]):
        raise ValueError("锁定复现仅接受已核验的 Canonical Noble 基础归档")
    if os.geteuid() == 0:
        raise PermissionError("不能用 root 构建 npm 应用")
    print(f"START {spec['name']} 基础归档与系统软件", flush=True)
    shutil.copyfile(obtain(cache, base, spec["base_url"] + base, digest), work / "base.wsl")
    inputs = work / "inputs"
    inputs.mkdir()
    system(inputs, cache / "system", distro)
    print(f"OK {spec['name']} 基础归档与系统软件\nSTART 应用、组件与技能", flush=True)
    apps = cache / "apps"
    apps.mkdir(exist_ok=True)
    runpy.run_path(str(PROJECT / "lib/app_inputs.py"))["build"](inputs, apps, obtain)
    lock = json.loads((PROJECT / "components.lock.json").read_bytes())
    COMPONENTS["prepare"](work, lock["packages"], False, True, lock["clash_assets"], cache=cache / "components")
    (work / "out").rename(inputs / "components")
    skills = runpy.run_path(str(PROJECT / "prepare_skills.py"))
    skills["prepare"](inputs, json.loads(skills["LOCK"].read_bytes())["skills"], cache / "skills", False)
    print("OK 应用、组件与技能", flush=True)


if __name__ == "__main__":
    build(Path("/work"), Path("/cache"), *sys.argv[1:])
