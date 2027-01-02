"""从已独立核验的 Ubuntu 瘦种子离线装配，不改变 Debian 历史后端。"""

import os
from pathlib import Path
import runpy
from types import SimpleNamespace


LIB = Path(__file__).resolve().parent
BACKEND = runpy.run_path(str(LIB / "archive_backend.py"))
PROJECTION = runpy.run_path(str(LIB / "noble_public_projection.py"))


def check_invocation(args, image):
    BACKEND["require_user"]()
    if (args.distro != "ubuntu-24.04" or args.profile not in ("core", "agent", "full")
            or (args.distro, args.profile) != (image["DISTRO"], image["PROFILE"])):
        raise ValueError("需要 Ubuntu 24.04 同档位装配目标")
    if args.seed.name != PROJECTION["NAME"]:
        raise ValueError("必须使用 Ubuntu 24.04 瘦种子原名，不接受 Debian 13 种子")
    if args.seed_sha256 is not None or (args.public_seed_sha256 is None) == (args.public_release_sha256 is None):
        raise ValueError("必须且只能提供一种 Ubuntu 瘦种子摘要或登记摘要")
    cache, out = BACKEND["output_paths"](args.cache, args.output)
    if image["FULL"]:
        if not args.runtime or not args.runtime_sha256:
            raise ValueError("Full 必须提供独立核验的 --runtime 和 --runtime-sha256")
        if out.is_relative_to(BACKEND["directory"](args.runtime)):
            raise ValueError("不能写入运行层目录")
    elif args.runtime is not None or args.runtime_sha256 is not None:
        raise ValueError("精简档位不接受运行层")
    seed_dir = args.seed.absolute().parent
    if seed_dir.name == "files" and out.is_relative_to(seed_dir.parent):
        raise ValueError("不能写入原交付目录")
    return cache, out


def assemble(args, image):
    cache, out = check_invocation(args, image)
    digest, size = args.public_seed_sha256, None
    if args.public_release_sha256 is not None:
        public = runpy.run_path(str(LIB / "noble_public_seed.py"))
        record, _ = public["approved"](args.public_release_sha256)
        digest, size = record["seed_sha256"], record["size"]
    print(f"模式=archive 目标={args.distro} 档位={args.profile} uid={os.getuid()} 输出={out}", flush=True)
    with BACKEND["workspace"](out.parent) as work, BACKEND["isolated"](work):
        seed = work / PROJECTION["NAME"]
        BACKEND["snapshot"](args.seed, digest, seed, size=size, local_public=True)
        PROJECTION["verify"](seed, digest, seed_input=True)
        print(f"OK Ubuntu 瘦种子、系统锁及未初始化状态 SHA-256={digest}", flush=True)

        inputs = work / "inputs"
        inputs.mkdir(mode=0o700)
        runtime = None
        if image["FULL"]:
            layer = runpy.run_path(str(LIB / "archive_runtime.py"))
            runtime = layer["verify"](args.runtime, args.runtime_sha256, work / "runtime")
        apps = runpy.run_path(str(LIB / "archive_apps.py"))
        entries = apps["prepare"](cache, inputs, args.distro, args.profile, runtime=runtime)
        remove = BACKEND["overlay"](image, entries)
        links = BACKEND["full_links"](image, entries, layer) if image["FULL"] else {}
        product = work / "delivery"
        target = product / image["SPEC"]["archive"]
        target.parent.mkdir(parents=True)
        stats = PROJECTION["TREE"]["rewrite"](seed, target, entries, remove, hardlinks=links)
        print(f"OK 流式覆盖和回读：{stats}", flush=True)
        image["write_delivery"](product)
        image["verify"](SimpleNamespace(archive=target, checksums=None), locked=True)
        # 不只核对源种子；应用覆盖、硬链接处理和重写后系统属性也必须保真。
        PROJECTION["check_metadata"](target)
        print("验收范围=静态；未运行 chroot、镜像内 just 导航、首次登录或服务", flush=True)
        image["publish"](product, out)
