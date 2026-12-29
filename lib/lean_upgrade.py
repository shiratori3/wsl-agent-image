"""只拼接到精简升级附件。无个人来源或模板历史，使用原事务的无历史分支。"""


def navigation():
    # 仅以普通用户运行系统配方的列表和帮助；不调用初始化、安装或个人配方。
    fixed = "--no-dotenv", "--justfile", RECIPE
    if b"setup" not in just(*fixed, "--list") or b"just -g list" not in just(*fixed):
        raise RuntimeError


_transaction_plan = plan


def plan(files, checks, release=None):
    if checks or release is not None:
        raise Refused("UNSUPPORTED")
    # 允许补齐或覆盖白名单内的系统命令。现场摘要参与确认令牌，交换前仍须复核。
    targets = {}
    for path, (_, data, mode, uid) in files.items():
        try:
            _, item = snapshot(path, mode)
        except (OSError, Refused):
            instance()  # 异产品缺目录时优先报告不支持，而非本地文件冲突。
            raise Refused("CONFLICT:" + path) from None
        targets[path] = digest(item[1]) if item else None, data, mode, uid
    prepared = _transaction_plan(targets, checks)
    # 沿用向导的两个版本字段，表示升级前后的命令清单指纹，不虚构 Git 历史。
    after = {path: digest(data) for path, (_, data, _, _) in targets.items()}
    before = after.copy()
    for path, (_, item) in prepared.changes.items():
        before[path] = digest(item[1]) if item else None

    def fingerprint(manifest):
        return digest(json.dumps(manifest, sort_keys=True).encode())[:40]

    return prepared._replace(notes=f":{fingerprint(before)}:{fingerprint(after)}:0:0:0")
