"""仅供受保护 main 的手动源码发布作业使用；不接管已有草稿或标签。"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
REPO = "shiratori3/wsl-agent-image"
API = f"/repos/{REPO}"
BASE = "b86471acf4c56ba95e8667a50e2bef62ded7a99b"
LOCK = "4ec0643d64320495966476bf0d92d09d1f20fe18fceb76eda5004753f742c3c0"
TAG = "debian13-sources-" + LOCK[:12]
ARCHIVE = TAG + ".tar"
# 写权限作业独立固定三份公开附件，不从下载目录取得预期摘要。
ASSETS = {
    ARCHIVE: (621578240, "e3eccf229735510abb2db6c0393d4e4c34ae190e34c5a62a86960370871c7c3b"),
    "inventory.json": (106424, "6104873621f0fcacb4b9f2fcbae970950c60a288133a47eafd27aa442f11e967"),
    "SHA256SUMS": (181, "168185be4d2270ff44cbc9ab171c232489e6003d632ed2d9d7152e68026a76e0"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def source(env):
    revision = env["GITHUB_SHA"]
    expected = {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/debian-sources.yml@refs/heads/main",
        "GITHUB_WORKFLOW_SHA": revision, "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ATTEMPT": "1", "SOURCES_REVIEWED": "true", "GITHUB_WORKSPACE": str(ROOT),
    }
    require(re.fullmatch("[0-9a-f]{40}", revision) and all(env.get(k) == v for k, v in expected.items()),
            "不是已确认的受保护 main 手动作业")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)

    require(git("rev-parse", "HEAD").decode().strip() == revision and
            not git("status", "--porcelain", "--untracked-files=all"), "检出非指定干净提交")
    git("merge-base", "--is-ancestor", BASE, revision)
    require(hashlib.sha256(git("show", BASE + ":lib/system.lock")).hexdigest() == LOCK and
            hashlib.sha256((ROOT / "lib/system.lock").read_bytes()).hexdigest() == LOCK, "系统锁不匹配")
    return revision


def request(token, method, route, data=None, *, asset=None):
    # 不跟随重定向，不采用 API 响应中的上传地址，不输出响应体或认证信息。
    host = "uploads.github.com" if asset else "api.github.com"
    headers = {"User-Agent": "wsl-agent-debian-sources", "Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if asset:
        headers.update({"Content-Length": str(ASSETS[asset][0]), "Content-Type": "application/octet-stream"})
    elif data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPSConnection(host, timeout=180 if asset else 30, blocksize=1 << 20)
    try:
        conn.request(method, API + route, data, headers)
        with conn.getresponse() as response:
            require(response.status == (201 if method == "POST" else 200),
                    f"GitHub {method} 返回 HTTP {response.status}")
            raw = response.read(1048577)
            require(len(raw) <= 1048576, "GitHub 响应越界")
            return json.loads(raw)
    finally:
        conn.close()


def verify_assets(items, names):
    require(len(items) == len(names) and {item["name"] for item in items} == set(names), "附件集合不符")
    for item in items:
        size, digest = ASSETS[item["name"]]
        require(item["state"] == "uploaded" and item["size"] == size and
                item["digest"] == "sha256:" + digest, "GitHub 附件未完成或摘要不符")


def publish(directory, revision, api):
    require(directory.resolve(strict=True) == directory and
            {p.name for p in directory.iterdir()} == set(ASSETS), "附件目录异常")
    for name, (size, digest) in ASSETS.items():
        path = directory / name
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size, "附件类型或大小异常")
        with path.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == digest, "附件摘要不符")

    def preflight():
        branch = api("GET", "/branches/main")
        require(branch["protected"] is True and branch["commit"]["sha"] == revision, "main 已变化或未保护")
        require(api("GET", "/git/matching-refs/tags/" + TAG) == [], "已有同名或同前缀标签，拒绝复用")

    def check(record, draft):
        require(record["id"] == rid and record["tag_name"] == TAG and record["target_commitish"] == BASE
                and record["name"] == title and record["body"] == notes
                and record["draft"] is draft and record["prerelease"] is False, "Release 身份或发布状态不符")

    preflight()
    title = "Debian 13 amd64 对应源码 · " + LOCK[:12]
    notes = (f"Debian 13 amd64：162 组直接源包和另 9 组 Built-Using 源包，共 559 件、620,975,504 字节。"
             f"请下载 `{ARCHIVE}`、`inventory.json` 和 `SHA256SUMS`，不是 GitHub 自动生成的项目快照。"
             "下载后运行 `sha256sum -c SHA256SUMS`，再将 tar 解到空目录，在其中重复校验。"
             "目录中的 `%3A` 表示版本中的冒号。\n\n"
             f"系统锁 SHA-256：`{LOCK}`\n\ntar SHA-256：`{ASSETS[ARCHIVE][1]}`\n\n"
             "各组件沿用各自许可。不含 RootFS、独立 Docker 软件或应用运行层，不涵盖所有间接依赖。"
             f"[审计范围](https://github.com/{REPO}/blob/{BASE}/docs/maintainers/audit/debian-core.md)")
    result = api("POST", "/releases", {"tag_name": TAG, "target_commitish": BASE, "body": notes,
                                       "name": title,
                                       "draft": True, "prerelease": False})
    rid = result["id"]
    require(type(rid) is int and rid > 0, "无效草稿编号")
    check(result, True)
    print(f"新草稿 {rid}；中断后须人工核对，禁止直接公开残缺附件", flush=True)
    route = f"/releases/{rid}"
    for name in ASSETS:
        with (directory / name).open("rb") as stream:
            uploaded = api("POST", route + "/assets?name=" + name, stream, asset=name)
        verify_assets([uploaded], [name])
    preflight()
    draft = api("GET", route)
    check(draft, True)
    verify_assets(draft["assets"], ASSETS)
    published = api("PATCH", route, {"draft": False, "make_latest": "false"})
    check(published, False)
    verify_assets(published["assets"], ASSETS)
    require(api("GET", "/git/ref/tags/" + TAG)["object"]["sha"] == BASE, "发布后标签提交不符")
    print(f"https://github.com/{REPO}/releases/tag/{TAG}")


if __name__ == "__main__":
    try:
        token = os.environ.pop("GITHUB_TOKEN")
        require(token and sys.flags.isolated, "需要隔离模式和作业令牌")
        publish(Path(os.environ["RUNNER_TEMP"]) / "sources", source(os.environ),
                lambda *a, **kw: request(token, *a, **kw))
    except Exception as exc:
        # 网络异常可能包含请求上下文；写入结果不明确时不得自动重试发布。
        sys.exit(f"发布未确认（{type(exc).__name__}），请核对草稿、附件和标签状态")
