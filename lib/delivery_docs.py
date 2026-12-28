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


def render(project, distro, packages):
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
    result = {}
    for name in COMMON:
        text = expand(docs / "common" / Path(name).name)
        if notice not in text.splitlines():
            raise ValueError(f"共用文档缺少使用边界：{name}")
        result[name] = text.encode()
    result[DISTRIBUTION] = detail.encode()
    return result
