"""仅供受保护的手动工作流调用；三个步骤不共享进程或凭据。"""

import http.client
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import ssl
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".tmp/seed-ci"
REPO = "shiratori3/wsl-agent-image"
PACKAGE = REPO + "-seeds"
REF = "refs/heads/main"
TARGETS = {"debian-13": ("SEED_DEBIAN_PIN", "debian13-agent.tar.gz"),
           "ubuntu-24.04": ("SEED_UBUNTU_PIN", "ubuntu2404-agent.tar.gz")}
SHA = "[0-9a-f]{64}"
REV = "[0-9a-f]{40}"
PIN = {"distro": r"debian-13|ubuntu-24\.04", "recipe": SHA, "revision": REV,
       "digest": "sha256:" + SHA, "baseline_sha": SHA}
API_LIMIT = 1024 * 1024


class Refusal(ValueError):
    """仅承载本模块固定的可公开提示。"""


def require(ok, message):
    if not ok:
        raise Refusal(message)


def checked(value, pattern=SHA):
    require(isinstance(value, str) and re.fullmatch(pattern, value), "种子标识或摘要格式错误")
    return value


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "记录字段重复")
    return dict(pairs)


def select(raw, distro, recipe, initialize):
    checked(recipe)
    if raw == "":
        require(initialize, "缺少基线记录，首次构建须明确选择初始化")
        return None
    pin = json.loads(raw, object_pairs_hook=unique)
    require(type(pin) is dict and pin.keys() == PIN.keys(), "基线记录字段错误")
    require(pin["distro"] == distro, "基线记录与目标发行版不符")
    for name, pattern in PIN.items():
        checked(pin[name], pattern)
    return pin if pin["recipe"] == recipe else None


def command(*args):
    # 不继承令牌、代理、工作流控制文件、Git 覆盖项或远端 Docker 上下文。
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(WORK / "home")}
    return subprocess.run(args, cwd=ROOT, env=env, check=True, capture_output=True).stdout.decode()


def source(stage):
    e = os.environ
    revision = checked(e["GITHUB_SHA"], REV)
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": REF, "GITHUB_REF_PROTECTED": "true", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/seed.yml@{REF}",
        "GITHUB_WORKFLOW_SHA": revision, "GITHUB_WORKSPACE": str(ROOT),
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "SEED_REVIEWED": "true",
    }
    require(all(e.get(k) == v for k, v in expected.items()), "工作流来源或材料确认不符")
    distro = e["SEED_DISTRO"]
    require(distro in TARGETS and stage in ("prepare", "build", "publish"), "目标或阶段错误")
    for key in ("SEED_INITIALIZE", "SEED_PUBLISH"):
        require(e[key] in ("true", "false"), "工作流开关无效")
    require(stage != "publish" or e["SEED_PUBLISH"] == "true", "试构建禁止发布")
    needs_read = stage == "prepare" and (e["SEED_PUBLISH"] == "true" or bool(e[TARGETS[distro][0]]))
    require((stage == "publish") == bool(e.get("SEED_WRITE_TOKEN"))
            and needs_read == bool(e.get("SEED_READ_TOKEN"))
            and (stage != "build") == bool(e.get("SEED_API_TOKEN")), "凭据缺失或阶段错误")
    require(command("git", "rev-parse", "HEAD").strip() == revision
            and not command("git", "status", "--porcelain", "--untracked-files=all"),
            "检出提交或工作树不符")
    return distro, revision


def api(path, token):
    require(token, "缺少权限核验凭据")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    conn = http.client.HTTPSConnection("api.github.com", timeout=30, context=context)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token,
                                           "User-Agent": "wsl-agent-image-seed"})
        with conn.getresponse() as response:
            require(response.status == 200, "GitHub 权限或来源不可确认")
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            require((transfer is None or (transfer.lower() == "chunked" and length is None))
                    and response.getheader("Content-Encoding", "identity").lower() == "identity",
                    "GitHub 响应编码不符")
            if length is not None:
                require(re.fullmatch("[0-9]{1,10}", length) and int(length) <= API_LIMIT, "GitHub 响应大小异常")
            raw = response.read(API_LIMIT + 1)
            require(len(raw) <= API_LIMIT and (length is None or len(raw) == int(length)), "GitHub 响应越界或截断")
            scopes = {s.strip() for s in response.getheader("X-OAuth-Scopes", "").split(",")}
            return json.loads(raw, object_pairs_hook=unique), scopes
    finally:
        conn.close()


def check_origin(revision):
    token = os.environ.pop("SEED_API_TOKEN")
    branch, _ = api(f"/repos/{REPO}/branches/main", token)
    require(branch["name"] == "main" and branch["protected"] is True and branch["commit"]["sha"] == revision,
            "已不是受保护 main 的当前提交")
    if os.environ["SEED_PUBLISH"] == "true":
        run = checked(os.environ["GITHUB_RUN_ID"], "[1-9][0-9]*")
        reviews, _ = api(f"/repos/{REPO}/actions/runs/{run}/approvals", token)
        actor = os.environ["GITHUB_ACTOR"].lower()
        require(any(r["state"] == "approved" and r["user"]["type"] == "User"
                    and r["user"]["login"].lower() != actor
                    and any(item["name"] == "seed-publish" for item in r["environments"])
                    for r in reviews), "未取得独立发布审批")


def authorization(write):
    package_id = checked(os.environ.get("SEED_PACKAGE_ID"), "[1-9][0-9]{0,19}")
    if write:
        require(os.environ["SEED_PUBLISH"] == "true" and os.environ.get("SEED_PREPARED_ID") == package_id,
                "审批的私有包与准备阶段不一致")
    pat = os.environ.pop("SEED_WRITE_TOKEN" if write else "SEED_READ_TOKEN")
    require(re.fullmatch("ghp_[A-Za-z0-9]{1,4092}", pat), "需要 classic PAT")
    user, scopes = api("/user", pat)
    require(user["login"] == "shiratori3", "令牌账号必须是私有包所有者")
    expected = ({"read:packages", "write:packages"}, {"write:packages"}) if write else ({"read:packages"},)
    require(scopes in expected, "需要专用最小权限 classic PAT")
    registry = runpy.run_path(str(ROOT / "lib/seed_registry.py"))["Registry"](
        PACKAGE, user["login"], pat, write=write, readonly_pat=not write)
    require(registry.private() is True and type(registry.package_id) is int and str(registry.package_id) == package_id,
            "未确认指定 ID 的私有包")
    return registry


def preflight():
    require(not os.path.lexists(ROOT / ".tmp"), "需要无缓存的全新检出")
    require(command("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}").strip()
            == "linux/amd64", "需要本机 Linux amd64 Docker")
    require(shutil.disk_usage(ROOT).free >= 12 * 1024**3, "工作区可用空间不足 12 GiB")
    WORK.mkdir(parents=True, mode=0o700)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as stream:
        for key, value in values.items():
            print(f"{key}={value}", file=stream)


def build(oci, distro, baseline, core):
    base = ("bash", "build.sh", "--distro", distro)
    digest = os.environ["SEED_BASELINE"]
    if digest == "cold":
        log = command(*base, "--build-baseline", baseline)
        digest, = re.findall(r"^BASELINE_SHA256=([0-9a-f]{64})$", log, re.M)
    args = (baseline, "--baseline-sha256", checked(digest))
    command(*base, "--verify-baseline", *args)
    command(*base, "--profile", "core", "--baseline", *args, "--reproduce", WORK / "core")
    sums = (core.parent / "SHA256SUMS.txt").read_text()
    core_sha, = [line.partition("  ")[0] for line in sums.splitlines()
                 if line.partition("  ")[2] == "files/" + core.name]
    oci["verify_core"](distro, core, checked(core_sha))
    output(baseline=digest, core=core_sha)
    print(f"已验收 {distro} 基线 {digest}、Core {core_sha}")


def main(stage):
    distro, revision = source(stage)
    oci = runpy.run_path(str(ROOT / "lib/seed_oci.py"))
    variable, archive = TARGETS[distro]
    baseline = WORK / "baseline"
    core = WORK / "core/files" / archive
    if stage == "build":
        build(oci, distro, baseline, core)
        return
    check_origin(revision)
    recipe = checked(oci["recipe"](distro))
    if stage == "prepare":
        raw = os.environ[variable]
        pin = select(raw, distro, recipe, os.environ["SEED_INITIALIZE"] == "true")
        preflight()
        if raw or os.environ["SEED_PUBLISH"] == "true":
            registry = authorization(False)
            if pin:
                oci["fetch_baseline"](registry, distro, pin["revision"], pin["digest"], pin["baseline_sha"], baseline)
            output(package_id=registry.package_id)
        output(baseline=pin["baseline_sha"] if pin else "cold")
        print("已提取锁定基线" if pin else "配方变化或显式初始化，将冷构建")
        return
    digest = checked(os.environ["SEED_BASELINE"])
    core_sha = checked(os.environ["SEED_CORE"])
    registry = authorization(True)
    record = oci["publish"](registry, distro, revision, baseline, digest, core, core_sha)
    require(record == dict(distro=distro, recipe=recipe, revision=revision, baseline_sha=digest,
                           digest=checked(record["digest"], PIN["digest"]), core_sha=core_sha),
            "发布记录与本次构建不符")
    print("私有种子发布记录：", json.dumps(record, sort_keys=True))
    print(f"独立复核后手动更新 {variable}：", json.dumps({k: record[k] for k in PIN}))


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Refusal as exc:
        sys.exit(str(exc))
    except Exception as exc:
        # 网络异常、外部构建输出和响应正文均不进入公开日志。
        sys.exit(f"种子步骤失败（{type(exc).__name__}），请核对受保护配置、权限、摘要与构建条件")
