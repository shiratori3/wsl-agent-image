"""拼入升级附件：只把系统出厂摘要、经核验的官方历史作为共同基线。"""

import ast
import difflib
import struct


_DEFAULTS = f"usr/local/lib/{PROJECT_SLUG}/defaults.json"
_HEAD = GIT_DIR + "HEAD"
_STABLE = GIT_DIR + "refs/heads/stable"
_LATEST = GIT_DIR + "refs/heads/latest"
_MAIN = GIT_DIR + "refs/heads/main"
_PACKED = GIT_DIR + "packed-refs"


def _read_upgrade(path, mode=None, reason="BRANCH"):
    try:
        item = snapshot(path, mode)[1]
        return item[1] if item else None
    except (OSError, Refused):
        raise Refused(reason) from None


def _packed_branches():
    result = {}
    for line in (_read_upgrade(_PACKED) or b"").splitlines():
        if line.startswith((b"#", b"^")):
            continue
        match = re.fullmatch(rb"([0-9a-f]{40}) (refs/[^ \0]+)", line)
        if not match:
            raise Refused("BRANCH")
        for path in (_MAIN, _STABLE, _LATEST):
            ref = path[len(GIT_DIR):].encode()
            if match[2].startswith(ref + b"/") or match[2] == ref and path in result:
                raise Refused("BRANCH")
            if match[2] == ref:
                result[path] = match[1] + b"\n"
    return result


def _packed_only(packed, latest):
    # 同名 loose 引用优先。stable 不随升级移动，latest 仅在指向目标版本时可省略写入。
    # 将省略集合纳入事务保护，防止有新出现的 loose 引用遮住被采信的 packed 值。
    return tuple(path for path in (_STABLE, _LATEST) if path in packed
                 and (path == _STABLE or packed[path] == latest)
                 and _read_upgrade(path) is None)


def _index_guard(data, shared=False):
    # 不使用仓库的配置或过滤器。按 Git index-format 跳过文件名，仅读取冲突 stage。
    body = data[:-20]
    if (len(body) < 12 or body[:4] != b"DIRC" or hashlib.sha1(body).digest() != data[-20:]):
        raise Refused("BRANCH")
    version, count = struct.unpack_from(">II", body, 4)
    if version not in (2, 3, 4):
        raise Refused("BRANCH")
    pos = 12
    for _ in range(count):
        start = pos
        flags = struct.unpack_from(">H", body, pos + 60)[0]
        if flags & 0x3000:
            raise Refused("BRANCH")
        pos += 64 if flags & 0x4000 else 62
        if version == 4:
            # v4 路径前缀压缩：变长整数后为 NUL 结尾的后缀，没有对齐补位。
            while body[pos] & 128:
                pos += 1
            pos += 1
        pos = body.index(0, pos) + 1
        if version < 4:
            pos += (start - pos) % 8
    links = []
    while pos < len(body):
        tag, length = struct.unpack_from(">4sI", body, pos)
        pos += 8
        if tag == b"link":
            if length < 20 or shared or links:
                raise Refused("BRANCH")
            oid = body[pos:pos + 20]
            if any(oid):
                base = _read_upgrade(GIT_DIR + "sharedindex." + oid.hex())
                if not base or base[-20:] != oid:
                    raise Refused("BRANCH")
                _index_guard(base, True)
                links.append(digest(base))
        pos += length
    if pos != len(body):
        raise Refused("BRANCH")
    return links


def upgrade_guard(release, previous=None):
    # 所有暂存内容留在原索引中；中断恢复不能依赖重启后可能变化的设备号。
    try:
        versions, bundle, _ = release
        if official_verify(bundle, versions) != (versions[-1][0], None):
            raise ValueError
    except (TypeError, ValueError, IndexError):
        raise Refused("BASELINE") from None
    init = initialization(release, previous)
    if init:
        return init
    try:
        with ExitStack() as stack:
            git = directory(stack, GIT_DIR.rstrip("/"))
            for leaf in ("commondir", "worktrees", "rebase-apply", "rebase-merge", "MERGE_HEAD",
                         "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer", "reftable"):
                try:
                    os.stat(leaf, dir_fd=git, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise Refused("BRANCH")
            state = [identity(os.fstat(git))[1:]]
            packed = _packed_branches()
            if packed:
                state.append(_packed_only(packed, official_pack(versions)[0].encode() + b"\n"))
            for path in (GIT_DIR + "index", _MAIN, _PACKED, _DEFAULTS):
                item = snapshot(path)[1]
                if path.endswith("/index"):
                    state.append(_index_guard(item[1] if item else b""))
                state.append((path, item and (item[0][1:], digest(item[1]), item[2])))
            return digest(repr(state).encode())
    except (OSError, Refused, ValueError, IndexError, struct.error):
        raise Refused("BRANCH") from None


def upgrade_targets(files, release):
    versions, bundle, _ = release
    oid, name, pack, idx = official_pack(versions)
    prefix = GIT_DIR + "objects/pack/" + name
    targets = {OFFICIAL_BUNDLE: (None, bundle, 0o644, 0)}
    latest = oid.encode() + b"\n"
    packed_only = _packed_only(_packed_branches(), latest)
    for path, data, mode in (
            (prefix + ".pack", pack, 0o444), (prefix + ".idx", idx, 0o444),
            (_STABLE, None, 0o600), (_HEAD, b"ref: refs/heads/stable\n", 0o600),
            (_LATEST, latest, 0o600)):
        if path in packed_only:
            continue
        # 首次配置时 umask 为 077；用户日常提交后也可能是 0644。保留原权限。
        try:
            item = snapshot(path)[1]
        except (OSError, Refused):
            raise Refused("BRANCH") from None
        if item:
            mode = stat.S_IMODE(item[0][2])
            if mode not in ((0o400, 0o444) if path.startswith(prefix) else (0o600, 0o644)):
                raise Refused("BRANCH")
        targets[path] = None, data, mode, 1000
    return targets


def _baseline(versions, installed):
    try:
        if installed is not None:
            return official_verify(installed, versions)
        # 没有系统 Bundle 的旧镜像先按原五项识别，Zsh 拆分前另核对出厂模板。
        defaults = json.loads(_read_upgrade(_DEFAULTS, 0o644, "BASELINE"))
        candidates = [version for version, tree in versions if "dot_zshrc" not in tree and all(
            (defaults.get("." + key[4:]) == digest(tree[key]) if key in tree else "." + key[4:] not in defaults)
            for key in _OFFICIAL_FULL)]
        if len(candidates) == 1:
            return candidates[0], None
    except (TypeError, ValueError, AttributeError, RecursionError):
        pass
    raise Refused("BASELINE")


def _original_tree(release, base):
    versions, _, legacy = release
    original = dict(versions)[base]
    if "dot_zshrc" in original or "dot_zshrc" not in versions[-1][1]:
        return original
    # 上次只更新过五项的实例仍使用原镜像的 Shell；不能假定它跟随 latest 变化过。
    try:
        defaults = json.loads(_read_upgrade(_DEFAULTS, 0o644, "BASELINE"))
        for _, tree in legacy:
            if tree.keys() == _LEGACY_ZSH and all(
                    defaults.get("." + key[4:]) == digest(data) for key, data in tree.items()):
                return original | tree
    except (TypeError, ValueError, AttributeError, RecursionError):
        pass
    raise Refused("BASELINE")


def _metadata_plan(files, release, pending):
    versions, bundle, _ = release
    installed = _read_upgrade(OFFICIAL_BUNDLE, 0o644, "BASELINE")
    base, previous = _baseline(versions, installed)
    targets = upgrade_targets(files, release)
    packed = _packed_branches()
    actual = {path: _read_upgrade(path, mode) for path, (_, _, mode, uid) in targets.items() if uid}
    actual[OFFICIAL_BUNDLE] = installed
    head = actual[_HEAD]
    stable = actual[_STABLE] if actual.get(_STABLE) is not None else packed.get(_STABLE)
    latest = actual[_LATEST] if actual.get(_LATEST) is not None else packed.get(_LATEST)
    # 新建 stable 只是复制 main 的指针；不检出文件，不改 main、索引和用户提交。
    if installed is None:
        main = _read_upgrade(_MAIN)
        tip = main if main is not None else packed.get(_MAIN)
        if not pending:
            if (head != b"ref: refs/heads/main\n" or stable is not None or latest is not None
                    or _STABLE in packed or _LATEST in packed):
                raise Refused("BRANCH")
    else:
        tip = stable
        count = [v for v, _ in versions].index(base) + 1
        expected = official_pack(versions[:count])[0].encode() + b"\n"
        if not pending and (head != b"ref: refs/heads/stable\n" or latest != expected):
            raise Refused("BRANCH")
    if not tip or not re.fullmatch(rb"(?!0{40})[0-9a-f]{40}\n", tip):
        raise Refused("BRANCH")
    if base != versions[-1][0]:
        bundle = official_build(versions, base)
    elif previous:
        bundle = installed
    result = {}
    for path, (_, data, mode, uid) in targets.items():
        old = actual[path]
        if path == OFFICIAL_BUNDLE:
            data = bundle
        elif path == _STABLE:
            data = tip
        elif path.endswith((".pack", ".idx")) and old is not None and old != data:
            raise Refused("BRANCH")
        result[path] = digest(old) if old is not None else None, data, mode, uid
    return base, result


def _check_combined(path, data):
    if re.search(rb"^(?:<{7}|={7}|>{7}|\|{7})(?:\s|$)", data, re.M):
        raise Refused("MERGE:" + path)
    if path.endswith("/justfile"):
        # 不执行用户配方或解析外部导入。拒绝两处独立编辑引入的同名入口。
        names = re.findall(rb"^@?([A-Za-z_][\w-]*)(?:[ \t]+[^:\n]*)?:(?!=)", data, re.M)
        names.extend(re.findall(rb"^alias[ \t]+([A-Za-z_][\w-]*)[ \t]*:=", data, re.M))
        if len(names) != len(set(names)):
            raise Refused("MERGE:" + path)


def _merge_text(path, base, local, desired):
    # 两层各自对照同一个上次官方版本，不把其中一层的私有修改复制到另一层。
    if local == desired or local == base:
        return desired, 0, 0
    if local is None or base is None:
        raise Refused("MERGE:" + path)
    if desired == base:
        _check_combined(path, local)
        return local, 0, 1
    lines = []
    for data in (base, local, desired):
        try:
            data.decode("utf-8")
        except UnicodeError:
            raise Refused("MERGE:" + path) from None
        if (not data or len(data) > 256 * 1024 or data.count(b"\n") > 4096
                or b"\0" in data or b"\r" in data or not data.endswith(b"\n")):
            raise Refused("MERGE:" + path)
        lines.append(data.splitlines(keepends=True))
    original, ours, theirs = lines
    edits = []
    for other in (ours, theirs):
        for tag, start, end, a, b in difflib.SequenceMatcher(None, original, other, autojunk=False).get_opcodes():
            if tag != "equal":
                edits.append((start, end, tuple(other[a:b])))
    # 相邻、交叠或同一位置的不同插入都交回用户；不生成冲突标记或显示正文。
    output = []
    cursor = 0
    for i, (start, end, replacement) in enumerate(sorted(set(edits))):
        if i and start <= cursor:
            raise Refused("MERGE:" + path)
        output.extend(original[cursor:start])
        output.extend(replacement)
        cursor = end
    combined = b"".join(output + original[cursor:])
    _check_combined(path, combined)
    return combined, 1, 0


def _dependencies(checks):
    result = {}
    for path, interfaces in checks.items():
        try:
            if not interfaces:
                item = snapshot(path, limit=None)[1]
                access = 0o400 if path.endswith(".js") else 0o500
                if not item or item[0][2] & access != access:
                    raise ValueError
                result[path] = ()
                continue
            item = snapshot(path)[1]
            if not item or not item[0][2] & 0o004:
                raise ValueError
            module = ast.parse(item[1].decode("utf-8"))
            if not set(interfaces) <= {n.name for n in module.body if isinstance(n, ast.FunctionDef)}:
                raise ValueError
            result[path] = (digest(item[1]),)
        except (OSError, Refused, SyntaxError, ValueError, RecursionError):
            raise Refused("DEPENDENCY:" + path) from None
    return result


def resolve_upgrade(files, checks, release, pending, init=None):
    versions, _, _ = release
    if init:
        base, result = init.base, init.targets.copy()
    else:
        base, result = _metadata_plan(files, release, pending)
    original = _original_tree(release, base)
    splitting = "dot_zshrc" in original and "dot_zshrc" not in dict(versions)[base]
    merged = kept = 0
    for path, (_, data, mode, uid) in files.items():
        if uid:
            key = path[len(SOURCE) + 1:] if path.startswith(SOURCE + "/") else "dot_" + path[len(HOME) + 2:]
            if versions[-1][1][key] != data:
                raise Refused("BASELINE")
        try:
            item = snapshot(path, mode)[1]
        except FileNotFoundError:
            raise Refused(("MISSING:" if uid and key in original else "CONFLICT:") + path) from None
        except (OSError, Refused):
            raise Refused("CONFLICT:" + path) from None
        local = item[1] if item else None
        old = digest(local) if local is not None else None
        if uid:
            if local is None and key in original:
                raise Refused("MISSING:" + path)
            if pending and old == pending["files"][path]["after"]:
                data = local
            else:
                # 文件拆分不是普通文本更新。旧入口里的用户代码可能已经负责加载片段，
                # 即使文本能合并也不能证明调用次数和时序仍然正确。
                if splitting and key == "dot_zshrc" and local not in (original[key], data):
                    raise Refused("MERGE:" + path)
                data, combined, preserved = _merge_text(path, original.get(key), local, data)
                merged += combined
                kept += preserved
        result[path] = old, data, mode, uid
    notes = pending["notes"] if pending else f":{base}:{versions[-1][0]}:{merged}:{kept}:0"
    return result, _dependencies(checks), notes
