"""按交付目录布局渲染共用文档和一份目标发行版说明。"""

from pathlib import Path
import re
import runpy


PACKAGES = runpy.run_path(str(Path(__file__).resolve().parents[1] / "update_packages.py"))
target = PACKAGES["UPGRADE"]["target"]
VERSION = PACKAGES["VERSION"]
COMMON = ("请先阅读.md", "files/快速开始.md", "files/常见问题与排障.md")
DISTRIBUTION = "files/发行版说明.md"
DOCUMENTS = (*COMMON, DISTRIBUTION)


def lean_wizard(script, slug, profile):
    """复用向导的身份复核与确认协议，只替换精简档的标记和操作说明。"""
    if profile not in ("core", "agent"):
        raise ValueError("未知精简档位")
    text = script.decode()
    start = text.index("选项 5 离线升级已有实例")
    end = text.index("选项 2、3 也使用同一份便携程序", start)
    text = text[:start] + f"选项 5 仅升级同产品 {profile} 档的五项系统命令。检查可能启动实例，写入前请备份。\n" + text[end:]
    start = text.index("            Write-Host '  更新团队命令、Zsh")
    end = text.index("        }\n        Write-Host '  组件清单", start)
    text = text[:start] + "            Write-Host '  只更新系统配方、帮助、终端入口、配置入口和代理模块，不动个人文件、系统包或应用。'\n" + text[end:]
    for old, new in (
        (slug + r"-v1\n", slug + f"-v1-{profile}" + r"\n"),
        ("离线升级已有实例的团队命令与官方配置", f"离线升级同发行版 {profile} 档的系统命令"),
        ("13 个专属系统组件", "5 个精简系统组件"),
        ("（含变更的版本元数据）", ""),
        ("请先关闭配置中心、停止改动文件并备份实例。", "请先停止改动系统命令并备份实例。"),
        ("保留本地自定义，无需升级。", "无需升级。"),
        ("Zsh 配置在新终端生效。", ""),
        ("模板版本", "命令指纹"),
        ("三方合并 $($Plan.Merged) 个文件，仅用户修改的文件保留 $($Plan.Kept) 个。", "不合并或覆盖个人配置。"),
    ):
        if old not in text:
            raise ValueError(f"精简向导模板缺少锚点：{old}")
        text = text.replace(old, new)
    return text.encode()


def render(project, distro, packages, profile="full"):
    spec = target(distro)
    other = target("ubuntu-24.04" if distro == "debian-13" else "debian-13")
    slug = spec["slug"]
    # 换包后的基础清单可以不含便携附件，沿用版本示例，不伪造固定版本。
    if not isinstance(packages, dict) or not isinstance(packages.get("zed") or {}, dict):
        raise ValueError("安装包清单格式不符")
    portable = (packages.get("zed") or {}).get("portable")
    suffix = "" if distro == "debian-13" else "-" + slug
    if portable is None and distro == "debian-13":
        zed_dir = "Zed-<版本>-Portable-x64"
    else:
        name = portable.get("fileName") if isinstance(portable, dict) else None
        if not isinstance(name, str) or not re.fullmatch(rf"Zed-{VERSION}-Portable-x64{re.escape(suffix)}\.zip", name):
            raise ValueError("便携 Zed ZIP 文件名与目标发行版不匹配")
        zed_dir = name.removesuffix(".zip")
    values = dict(title=spec["title"], slug=slug, archive=spec["archive"],
                  win_archive=spec["archive"].replace("/", "\\"),
                  prefix=slug.removesuffix("-agent"), zed_dir=zed_dir)

    def expand(path):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通文档模板：{path}")
        text = re.sub(r"\{\{([a-z_]+)\}\}", lambda m: values.get(m[1], m[0]), path.read_text(encoding="utf-8"))
        if "{{" in text or "}}" in text:
            raise ValueError(f"文档含未展开的占位符：{path}")
        if other["id"] in text.lower():
            raise ValueError(f"文档与目标发行版不匹配：{path}")
        return text

    docs = project / "docs"
    detail = expand(docs / "distributions" / f"{distro}.md")
    notice = next((line for line in detail.splitlines() if line.startswith(">")), "")
    if not notice[1:].strip():
        raise ValueError(f"发行版说明缺少使用边界：{distro}")
    values["notice"] = notice
    if profile != "full":
        if profile not in ("core", "agent"):
            raise ValueError("未知镜像档位")
        values.update(
            profile=profile,
            platform=("系统预装 Chromium 及沙箱。请以普通用户运行 `chromium`，不要关闭沙箱。"
                      if spec["native_chromium"] else
                      "保留 WSLg，不预装 Linux Chromium。用 Windows Chrome 打开开发服务的 localhost 地址，按 F12 调试。"),
            tools="预装 Zsh、tmux、just、chezmoi、mise、Node.js、pnpm、Bun 和 uv。"
                  + ("另有独立的 OpenCode 和 RTK；使用前自行配置所需的模型服务。" if profile == "agent" else ""),
            commands="`just -g list` 查看命令，`just -g setup` 设置 Windows NAT 代理或关闭镜像代理，重新打开 Zsh 生效。"
                     + ("`just -g setup codex` 从内置材料安装 Codex CLI，登录需另行授权。" if profile == "agent" else ""),
        )
        result = {name: expand(docs / "lean" / Path(name).name).encode() for name in DOCUMENTS}
        if not all(notice.encode() in text.splitlines() for text in result.values()):
            raise ValueError("精简文档缺少使用边界")
        return result
    result = {}
    for name in COMMON:
        text = expand(docs / "common" / Path(name).name)
        if notice not in text.splitlines():
            raise ValueError(f"共用文档缺少使用边界：{name}")
        result[name] = text.encode()
    result[DISTRIBUTION] = detail.encode()
    return result
