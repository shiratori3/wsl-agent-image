"""拼入升级附件：仅用可信历史补建本地 Git，不解析用户 Git 配置或执行 Git。"""


_GIT_ROOT = GIT_DIR.rstrip("/")
_INDEX = GIT_DIR + "index"
_CONFIG = (b"[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n"
           b"\tbare = false\n\tlogallrefupdates = true\n")
_DIRS = ("objects", "objects/info", "objects/pack", "refs", "refs/heads", "refs/tags")
_EMPTY_HEADS = (b"ref: refs/heads/main\n", b"ref: refs/heads/master\n")


def _official_index(tree):
    # Git 索引 v2。文件名、模式和 blob 仅取自旧版公开树，stat 缓存留空。
    result = bytearray(struct.pack(">4sII", b"DIRC", 2, len(tree)))
    for path, data in sorted(tree.items()):
        name = path.encode("ascii")
        oid = hashlib.sha1(b"blob %d\0" % len(data) + data).digest()
        entry = struct.pack(">24xI12x20sH", 0o100644, oid, len(name)) + name
        result.extend(entry + bytes(8 - len(entry) % 8))
    return bytes(result) + hashlib.sha1(result).digest()


def _empty_index(data):
    # 只接受零项索引和 read-tree --empty 的空树缓存；不猜测扩展或拆分索引。
    body = struct.pack(">4sII", b"DIRC", 2, 0)
    tree = b"\0" + b"0 0\n" + hashlib.sha1(b"tree 0\0").digest()
    return any(data == value + hashlib.sha1(value).digest()
               for value in (body, body + struct.pack(">4sI", b"TREE", len(tree)) + tree))


def _git_present():
    with ExitStack() as stack:
        source = directory(stack, SOURCE)
        try:
            info = os.stat(".git", dir_fd=source, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(info.st_mode) or not trusted(info, 1000):
            raise Refused("REPOSITORY")
        return True


def initialization(release, previous):
    saved = json.loads(previous[1]).get("init") if previous else None
    if previous and not saved:
        return None  # 原有事务不能改走建库路径。
    try:
        present = _git_present()
        if present and not saved:
            # 正常分支（含 packed 引用）沿用原迁移策略。已提交但丢失索引不能补建。
            index = snapshot(_INDEX)[1]
            if any(snapshot(path)[1] for path in (_MAIN, _STABLE, _LATEST, _PACKED)):
                if not index:
                    raise Refused("REPOSITORY")
                return None
        return GitInit(release, saved, present)
    except (OSError, Refused) as error:
        if str(error) == "BASELINE":
            raise
        raise Refused("REPOSITORY") from None


def _open_tree(stack, parent, leaf):
    fd = os.open(leaf, DIRECTORY, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


class GitInit:
    """已有空仓只交换白名单叶子；缺仓时一次性发布整个目录，不覆盖并发出现的仓库。"""

    def __init__(self, release, saved, present):
        self.new = saved["new"] if saved else not present
        self.published = present
        self.saved = saved
        self.prepared = None
        self.source = instance_source()
        versions, bundle, _ = release
        installed = _read_upgrade(OFFICIAL_BUNDLE, 0o644, "BASELINE")
        self.base = saved["base"] if saved else _baseline(versions, installed)[0]
        if self.base != versions[-1][0]:
            bundle = official_build(versions, self.base)
        elif installed:
            bundle = installed
        latest, name, pack, idx = official_pack(versions)
        stable = _official_latest(versions)[1][self.base]
        prefix = "objects/pack/" + name
        self.entries = {
            prefix + ".pack": (pack, 0o444), prefix + ".idx": (idx, 0o444),
            "refs/heads/stable": (stable + b"\n", 0o600),
            "refs/heads/latest": (latest.encode() + b"\n", 0o600),
            "HEAD": (b"ref: refs/heads/stable\n", 0o600),
            "index": (_official_index(dict(versions)[self.base]), 0o600),
        }
        self.targets = {OFFICIAL_BUNDLE: (digest(installed) if installed is not None else None,
                                          bundle, 0o644, 0)}
        if self.new:
            self.entries["config"] = _CONFIG, 0o600
            self.fingerprint = saved and saved["tree"]
        else:
            for leaf, (data, mode) in self.entries.items():
                path = GIT_DIR + leaf
                item = snapshot(path)[1]
                if not saved:
                    if leaf == "HEAD":
                        if not item or item[1] not in _EMPTY_HEADS:
                            raise Refused("REPOSITORY")
                    elif item and (leaf != "index" or not _empty_index(item[1])):
                        raise Refused("REPOSITORY")
                if item:
                    mode = stat.S_IMODE(item[0][2])
                    if mode not in ((0o444,) if leaf.startswith("objects/") else (0o600, 0o644)):
                        raise Refused("REPOSITORY")
                self.targets[path] = digest(item[1]) if item else None, data, mode, 1000
            self.fingerprint = self.inspect()
        self.defaults = snapshot(_DEFAULTS)[1]
        item = self.defaults
        self.guard = digest(repr((self.base, self.new, item and
                                  (item[0][1:], digest(item[1]), item[2]))).encode())
        self.binding = {"new": self.new, "base": self.base, "tree": self.fingerprint}
        if saved and self.new:
            self.binding["stage"] = saved["stage"]
        self.verify()

    def inspect(self, private=None, *, removing=False, pending=None):
        # 不递归遍历任意用户目录。仅打开 Git 标准目录和已知普通叶子；事务锁另行验证。
        with ExitStack() as stack:
            root = (directory(stack, _GIT_ROOT) if private is None
                    else _open_tree(stack, private, "repo"))
            dirs = {"": root}
            state = []
            seen = set()
            for name in ("", *_DIRS, "branches", "hooks", "info"):
                if name not in dirs:
                    if name in _DIRS:
                        raise Refused("REPOSITORY")
                    continue
                fd = dirs[name]
                info = os.fstat(fd)
                if not trusted(info, 1000) or info.st_mode & 0o700 != 0o700:
                    raise Refused("REPOSITORY")
                state.append((name, identity(info)[1:]))
                with os.scandir(fd) as listing:
                    for child in listing:
                        path = os.path.join(name, child.name)
                        if path in _DIRS or not self.new and path in ("branches", "hooks", "info"):
                            dirs[path] = _open_tree(stack, fd, child.name)
                        elif GIT_DIR + path in INIT_LOCKS:
                            if removing:
                                git_lock(fd, child.name, pending)
                        elif path in self.entries:
                            if self.new:
                                data, mode = self.entries[path]
                                item = read_at(fd, child.name, 1000, mode)
                                if not item or item[1] != data:
                                    raise Refused("CHANGED")
                                state.append((path, item[0][1:], item[2]))
                                seen.add(path)
                        elif not self.new and (path in ("config", "description", "info/exclude")
                                               or re.fullmatch(r"hooks/[\w-]+\.sample", path)):
                            item = read_at(fd, child.name, 1000, limit=65536)
                            if not item or path == "config" and item[1] != _CONFIG or len(seen) >= 64:
                                raise Refused("REPOSITORY")
                            state.append((path, item[0][1:], digest(item[1]), item[2]))
                            seen.add(path)
                        else:
                            raise Refused("REPOSITORY")
            if "config" not in seen or self.new and seen != self.entries.keys():
                raise Refused("REPOSITORY")
            return digest(repr(sorted(state)).encode())

    def verify(self):
        if (instance_source() != self.source or _git_present() != self.published
                or self.published and self.inspect() != self.fingerprint
                or snapshot(_DEFAULTS)[1] != self.defaults):
            raise Refused("CHANGED")

    def private(self, stack, root_etc):
        name = self.binding["stage"]
        if not re.fullmatch(re.escape(STAGE_PREFIX) + r"[0-9a-f]{32}", name):
            raise Refused("PENDING")
        fd = _open_tree(stack, root_etc, name)
        info = os.fstat(fd)
        if not trusted(info, 0) or stat.S_IMODE(info.st_mode) != 0o700:
            raise Refused("PENDING")
        return fd

    def prepare(self, etc, staging, record):
        # 暂存目录在 root 私有父目录内。先落盘并绑定每个 inode，再发布待决记录。
        with ExitStack() as stack, ExitStack() as partial:
            os.mkdir("repo", 0o700, dir_fd=etc)
            partial.callback(os.rmdir, "repo", dir_fd=etc)
            dirs = {"": _open_tree(stack, etc, "repo")}
            for path in _DIRS:
                parent, leaf = os.path.split(path)
                os.mkdir(leaf, 0o700, dir_fd=dirs[parent])
                partial.callback(os.rmdir, leaf, dir_fd=dirs[parent])
                dirs[path] = _open_tree(stack, dirs[parent], leaf)
            for fd in dirs.values():
                os.fchown(fd, 1000, 1000)
                os.fchmod(fd, 0o700)
            for path, (data, mode) in self.entries.items():
                parent, leaf = os.path.split(path)
                stage(dirs[parent], leaf, (None, data, mode, 1000))
                partial.callback(os.unlink, leaf, dir_fd=dirs[parent])
            self.fingerprint = self.inspect(etc)
            self.binding.update(tree=self.fingerprint, stage=staging)
            record = json.dumps({**json.loads(record), "init": self.binding},
                                sort_keys=True, separators=(",", ":")).encode()
            for fd in reversed(dirs.values()):
                os.fsync(fd)
            os.fsync(etc)
            partial.pop_all()
            self.prepared = etc
            return record

    def private_dirs(self, stack):
        dirs = {"": _open_tree(stack, self.prepared, "repo")}
        for path in _DIRS:
            parent, leaf = os.path.split(path)
            dirs[path] = _open_tree(stack, dirs[parent], leaf)
        return dirs

    def publish(self, stack, root_etc, etc, pending):
        if self.saved:
            self.prepared = self.private(stack, root_etc)
        self.verify()
        if self.inspect(self.prepared) != self.fingerprint:
            raise Refused("PENDING")
        # 上次回滚可能已经释放部分或全部锁。每次都在私有目录内补齐并复核，再公开仓库。
        dirs = self.private_dirs(stack)
        for path in INIT_LOCKS:
            parent, leaf = os.path.split(path[len(GIT_DIR):])
            fd = dirs[parent]
            if not git_lock(fd, leaf, pending):
                name = secrets.token_hex(16)
                expected = stage(etc, name, (None, lock_bytes(pending), 0o600, 0))
                try:
                    rename(etc, name, fd, leaf, RENAME_NOREPLACE)
                except BaseException:
                    # 信号可能落在重命名前后，只清理由本轮创建且仍在暂存位置的锁。
                    if matches(etc, name, 0, expected):
                        os.unlink(name, dir_fd=etc)
                    raise
                os.fsync(fd)
        for path in INIT_LOCKS:
            parent, leaf = os.path.split(path[len(GIT_DIR):])
            if not git_lock(dirs[parent], leaf, pending):
                raise Refused("CHANGED")
        if self.inspect(self.prepared, removing=True, pending=pending) != self.fingerprint:
            raise Refused("CHANGED")
        source = directory(stack, SOURCE)
        if identity(os.fstat(source)) != self.source:
            raise Refused("CHANGED")
        rename(self.prepared, "repo", source, ".git", RENAME_NOREPLACE)
        self.published = True
        os.fsync(source)
        os.fsync(self.prepared)
        self.verify()

    def withdraw(self, pending):
        # 只撤回本次发布且白名单未变的目录。陌生内容、替换件或并发占位一律留现场。
        if self.prepared is None:
            return True
        try:
            with ExitStack() as stack:
                try:
                    os.stat("repo", dir_fd=self.prepared, follow_symlinks=False)
                except FileNotFoundError:
                    source = directory(stack, SOURCE)
                    if (identity(os.fstat(source)) != self.source
                            or self.inspect(removing=True, pending=pending) != self.fingerprint):
                        raise Refused("CHANGED")
                    rename(source, ".git", self.prepared, "repo", RENAME_NOREPLACE)
                    try:
                        if self.inspect(self.prepared, removing=True, pending=pending) != self.fingerprint:
                            raise Refused("CHANGED")
                    except BaseException:
                        rename(self.prepared, "repo", source, ".git", RENAME_NOREPLACE)
                        raise
                    os.fsync(source)
                    os.fsync(self.prepared)
                return self.inspect(self.prepared, removing=True, pending=pending) == self.fingerprint
        except BaseException:
            return False

    def discard(self, pending):
        # 只有业务回滚完成且待决记录已移除，才能销毁恢复材料。
        with ExitStack() as stack:
            dirs = self.private_dirs(stack)
            if self.inspect(self.prepared, removing=True, pending=pending) != self.fingerprint:
                raise Refused("CHANGED")
            for path in INIT_LOCKS:
                parent, leaf = os.path.split(path[len(GIT_DIR):])
                if git_lock(dirs[parent], leaf, pending):
                    os.unlink(leaf, dir_fd=dirs[parent])
            for path, (data, mode) in self.entries.items():
                parent, leaf = os.path.split(path)
                if read_at(dirs[parent], leaf, 1000, mode)[1] != data:
                    raise Refused("CHANGED")
                os.unlink(leaf, dir_fd=dirs[parent])
            for path in reversed(_DIRS):
                parent, leaf = os.path.split(path)
                os.rmdir(leaf, dir_fd=dirs[parent])
            os.rmdir("repo", dir_fd=self.prepared)


def instance_source():
    with ExitStack() as stack:
        return identity(os.fstat(directory(stack, SOURCE)))
