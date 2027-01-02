"""从可信未初始化 Core 归档和只读缓存离线装配应用，不展开或执行系统树。"""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import runpy
import signal
import stat
import sys
import tempfile
from types import SimpleNamespace


LIB = Path(__file__).resolve().parent


def directory(path):
    path = path.absolute()
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError(f"需要不经过链接的普通目录：{path}")
    return path


def snapshot(seed, expected, dest, *, size=None, local_public=False):
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("需要独立可信的 Core 归档 SHA-256")
    if seed.absolute() != seed.resolve(strict=True):
        raise ValueError("Core 归档路径不能经过链接")
    fd = os.open(seed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Core 归档必须是独立普通文件")
        if size is not None and info.st_size != size:
            raise ValueError("公开种子大小不符")
        if local_public:
            # seed_oci 也加载本模块；仅在本地瘦种子入口按需读取同一归档上限。
            limit = runpy.run_path(str(LIB / "seed_oci.py"))["LIMITS"][2]
            if not 0 < info.st_size <= limit:
                raise ValueError(f"本地瘦种子大小必须为 1 至 {limit} 字节")
        digest = hashlib.sha256()
        with dest.open("xb") as target:
            remaining = info.st_size
            while remaining:
                block = source.read(min(1024 * 1024, remaining))
                if not block:
                    raise ValueError("种子文件被截断")
                remaining -= len(block)
                digest.update(block)
                target.write(block)
            if source.read(1):
                raise ValueError("种子文件长度改变")
    if digest.hexdigest() != expected:
        raise ValueError("Core 归档与独立可信摘要不符")


@contextmanager
def isolated(work):
    # 避免继承个人 Git 配置、命令覆盖项、代理、tar 参数或输出权限掩码。
    previous = os.environ.copy()
    mask = os.umask(0o022)
    try:
        os.environ.clear()
        os.environ.update(PATH="/usr/bin:/bin", HOME=str(work), TMPDIR=str(work), LANG="C.UTF-8",
                          GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                          GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        yield
    finally:
        os.umask(mask)
        os.environ.clear()
        os.environ.update(previous)


def full_scope(image, entries, roots, required):
    home = image["AGENT"]
    team = image["TEAM"]
    entries[image["INIT"]] = (team["runtime"](image["PINNED_SCRIPTS"][image["INIT"]][0].read_bytes()),
                              0o755, 0, None)
    roots.update((home + ".local/lib/dsh/node", home + f".local/share/pnpm/{image['SLUG']}-apps",
                  image["BETTER_PASEO_DIR"], image["MAGPIE_DIR"],
                  image["MODEL_ROOT"] + image["PROVISION"]["MODEL_REV"], team["SKILL_ROOT"].rstrip("/")))
    required.update((image["INIT"], *image["SKILL_LINKS"], image["MAGPIE_CONFIG"],
                     *(name for name in (*image["REQUIRED_FILES"], *image["EXECUTABLES"])
                       if name.startswith(home)),
                     *(home + n for n in (".paseo", ".paseo/config.json", ".config/magpie",
                                          ".local/share/pnpm/bin/paseo", ".local/lib/dsh/node/bin/node"))))
    for unit in image["USER_UNITS"]:
        required.update((image["UNIT_PATH"] + unit, image["UNIT_PATH"] + "default.target.wants/" + unit))
    private = {home + suffix for suffix in (".paseo", ".config/magpie", ".config/magpie/library",
                                            ".config/opencode", ".config/opencode/skills",
                                            ".config/" + image["SLUG"])}
    private.update(name for name in image["SOURCE_DIRS"] if (name + "/").startswith(team["SOURCE"]))
    required.update(private)
    for name in private:
        if entries.get(name) != (None, 0o700, 1000, None):
            raise ValueError(f"Full 私有目录属性不符：{name}")
    for name in image["PROVISION"]["LICENSE_ROLES"]:
        required.add(home + f".local/share/doc/{image['SLUG']}-apps/{name}.txt")


def overlay(image, entries):
    """独立于实际输入确定替换范围；不能让漏装的文件从种子中悄悄继承。"""
    base = image if not image["FULL"] else runpy.run_path(
        str(LIB.parent / "image.py"), init_globals={"DISTRO": image["DISTRO"], "PROFILE": "agent"})
    roots = {*base["RUNTIME_DIRS"], base["APP_DOC"].rstrip("/")}
    required = {*image["TEAM_FILES"], *image["CHEZ_FILES"], *image["OPTIONAL_FILES"],
                *(name for name in base["LEAN_FILES"] if name.startswith(image["AGENT"])),
                base["NODE_HOME"] + "bin/node"}
    if image["FULL"]:
        full_scope(image, entries, roots, required)
    prefixes = tuple(root + "/" for root in roots)
    if missing := required - entries.keys():
        raise ValueError("本地装配缺少必需项：" + ", ".join(sorted(missing)))
    for name, (_, _, uid, _) in entries.items():
        if name not in required and name not in roots and not name.startswith(prefixes):
            raise ValueError(f"超出应用装配范围：{name}")
        if uid != (1000 if name.startswith(image["AGENT"]) else 0):
            raise ValueError(f"应用目标属主不符：{name}")
    # 绑定脚本和产品标记与目标档位成对生成；账号、组、WSL 等不在写入范围内。
    entries[image["MARKER"]] = image["MARKER_TEXT"].encode(), 0o644, 0, None
    entries[image["WINDOWS_BIND"]] = image["binding_script"](), 0o755, 0, None
    return roots | {name for name in entries if not name.startswith(prefixes)}


def require_user():
    if os.getuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid():
        raise ValueError("archive 仅允许普通用户执行")
    if not sys.flags.isolated:
        raise ValueError("请使用 python3 -IB image.py archive，避免载入个人配置")


def full_links(image, entries, layer):
    # 只复现已锁定 esbuild 的 Linux 硬链接优化；不执行 install.js 或其下载回退。
    root = image["AGENT"] + f".local/share/pnpm/{image['SLUG']}-apps/"
    native = "paseo/node_modules/@esbuild/linux-x64/bin/esbuild"
    source = root + native
    cli = root + "paseo/node_modules/esbuild/bin/esbuild"
    for key, digest in ((source, layer["NATIVE"][native]),
                        (cli, "3d1037d9a128440856daec17f4358ebb465b73823858a88a5fe1ce702cc17944")):
        path, mode, owner, link = entries[key]
        if (mode, owner, link) != (0o755, 1000, None) or image["digest"](path) != digest:
            raise ValueError("esbuild 入口与锁定安装配方不符")
    entries[cli] = entries[source]
    return {source: cli}


def output_paths(cache, output):
    cache = directory(cache)
    parent = directory(output.parent)
    info = parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("输出父目录必须归当前用户所有且禁止组或其他人写入")
    out = parent / output.name
    if os.path.lexists(out) or out.is_relative_to(cache):
        raise ValueError("输出目录必须不存在且位于只读缓存外")
    return cache, out


def check_invocation(args, image):
    require_user()
    if (args.distro, args.profile) != (image["DISTRO"], image["PROFILE"]):
        raise ValueError("不支持此归档装配目标")
    public = getattr(args, "public_seed_sha256", None)
    release = getattr(args, "public_release_sha256", None)
    if public is not None or release is not None:
        if args.seed_sha256 is not None or (public is not None and release is not None):
            raise ValueError("完整 Core、瘦种子归档和公开登记摘要必须互斥")
        if args.distro != "debian-13" or args.seed.name != "debian13-public-seed.tar.gz":
            raise ValueError("公开瘦种子只适用于 Debian 13，必须使用原名")
    elif args.seed.name != Path(image["SPEC"]["archive"]).name:
        raise ValueError("需要同发行版原名的 Core 成品归档，不接受账号创建前的系统基线")
    cache, out = output_paths(args.cache, args.output)
    if image["FULL"]:
        if not args.runtime or not args.runtime_sha256:
            raise ValueError("Full 必须提供独立核验的 --runtime 和 --runtime-sha256")
        if out.is_relative_to(directory(args.runtime)):
            raise ValueError("不能写入运行层目录")
    elif args.runtime is not None or args.runtime_sha256 is not None:
        raise ValueError("精简档位不接受运行层")
    seed_dir = args.seed.absolute().parent
    if seed_dir.name == "files" and out.is_relative_to(seed_dir.parent):
        raise ValueError("不能写入原交付目录")
    return cache, out


@contextmanager
def workspace(parent):
    def terminate(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise InterruptedError("归档装配收到终止信号")

    with tempfile.TemporaryDirectory(dir=parent, prefix=".archive-") as tmp:
        print(f"私有暂存目录={tmp}", flush=True)
        previous = signal.signal(signal.SIGTERM, terminate)
        try:
            yield Path(tmp)
        finally:
            signal.signal(signal.SIGTERM, previous)


def assemble(args, image):
    cache, out = check_invocation(args, image)
    public_digest = getattr(args, "public_seed_sha256", None)
    release = getattr(args, "public_release_sha256", None)
    if public_digest is None and release is None and args.seed_sha256 is None:
        raise ValueError("必须提供独立可信的种子或登记摘要")
    print(f"模式=archive 目标={args.distro} 档位={args.profile} uid={os.getuid()} 输出={out}", flush=True)
    with workspace(out.parent) as work:
        with isolated(work):
            seed = work / "seed.tar.gz"
            if public_digest is not None or release is not None:
                size = None
                if release is not None:
                    public = runpy.run_path(str(LIB / "public_seed.py"))
                    record, _ = public["approved"](release)
                    public_digest, size = record["seed_sha256"], record["size"]
                    projection = public["PROJECTION"]
                else:
                    projection = runpy.run_path(str(LIB / "public_projection.py"))
                snapshot(args.seed, public_digest, seed, size=size, local_public=release is None)
                projection["verify"](seed, public_digest, seed_input=True)
                print(f"OK 公开瘦种子、系统锁及未初始化状态 SHA-256={public_digest}", flush=True)
            else:
                snapshot(args.seed, args.seed_sha256, seed)
                core = image if args.profile == "core" else runpy.run_path(
                    str(LIB.parent / "image.py"), init_globals={"DISTRO": args.distro, "PROFILE": "core"})
                core["verify_image"](seed, locked=True, seed_input=True)
                print(f"OK 私有 Core 快照、系统锁和未初始化状态 SHA-256={args.seed_sha256}", flush=True)
            inputs = work / "inputs"
            inputs.mkdir(mode=0o700)
            apps = runpy.run_path(str(LIB / "archive_apps.py"))
            runtime = None
            if image["FULL"]:
                layer = runpy.run_path(str(LIB / "archive_runtime.py"))
                runtime = layer["verify"](args.runtime, args.runtime_sha256, work / "runtime")
            entries = apps["prepare"](cache, inputs, args.distro, args.profile, runtime=runtime)
            remove = overlay(image, entries)
            hardlinks = full_links(image, entries, layer) if image["FULL"] else {}
            print(f"OK 本地应用装配：{len(entries)} 项，替换根 {len(remove)} 个", flush=True)
            product = work / "delivery"
            target = product / image["SPEC"]["archive"]
            target.parent.mkdir(parents=True)
            tree = runpy.run_path(str(LIB / "archive_tree.py"))
            stats = tree["rewrite"](seed, target, entries, remove, hardlinks=hardlinks)
            print(f"OK 流式覆盖和回读：{stats}", flush=True)
            image["write_delivery"](product)
            image["verify"](SimpleNamespace(archive=target, checksums=None), locked=True)
            print("验收范围=静态；未运行 chroot、镜像内 just 导航、首次登录或服务", flush=True)
            image["publish"](product, out)
