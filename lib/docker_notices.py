"""补入 Debian 锁定版本的上游根目录原文，不覆盖内含程序或依赖的许可审计。"""

from hashlib import sha256
from pathlib import Path


LIB = Path(__file__).resolve().parent
ASSETS = LIB.parent / "assets/docker-notices"
LOCK = LIB / "system.lock"

# 来源为下列标签 URL 加文件名；升级时同时核对标签根树、原文字节与 deb 身份。
PINS = {
    # https://raw.githubusercontent.com/docker/buildx/v0.39.1/
    # 根树 334b63fe2bb0f0e89a8fd067704a0d113f57ec25 无 NOTICE。
    "docker-buildx-plugin": (
        "0.39.1-1~debian.13~trixie",
        "23ce9f5e567db2c482c4d62d9e3816d6adc27776b1459905ecfef89bbee52008",
        {"LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"},
    ),
    # https://raw.githubusercontent.com/moby/moby/docker-v29.10.2/
    "docker-ce": (
        "5:29.10.2-1~debian.13~trixie",
        "65d17c2375af8ad5279245b3aa47ffa353321d4de1c25eabe17f8b1e42519d4c",
        {
            "LICENSE": "7c87873291f289713ac5df48b1f2010eb6963752bbd6b530416ab99fc37914a8",
            "NOTICE": "a249c4197359eee43031d16cecb172326f92ee7b6701af99dfe5c3e5b3d5eca9",
        },
    ),
    # https://raw.githubusercontent.com/docker/cli/v29.10.2/
    "docker-ce-cli": (
        "5:29.10.2-1~debian.13~trixie",
        "30db99b3dd3b948e9c18749307fdcaf55724c26f5b7a6a7a029dc0eb1ec95f67",
        {
            "LICENSE": "2d81ea060825006fc8f3fe28aa5dc0ffeb80faf325b612c955229157b8c10dc0",
            "NOTICE": "a8c869fbda819afb8d80e0ac19bac52e766bc6c19cb38cf94f52d64c4be2aab6",
        },
    ),
    # https://raw.githubusercontent.com/docker/compose/v5.8.1/
    "docker-compose-plugin": (
        "5.8.1-1~debian.13~trixie",
        "94ba7becf78e18a02ce29f1d6d33a9baef0b71de040865130c5a37202387cf31",
        {
            "LICENSE": "58d1e17ffe5109a7ae296caafcadfdbe6a7d176f0bc4ab01e12a689b0499d8bd",
            "NOTICE": "b7dca0a6b01fa7365e4892877a6321179ee343d72ee87a96cfc222141b99a1e6",
        },
    ),
}


def notices() -> dict[str, bytes]:
    """仅在锁定包与许可原文均匹配时返回归档相对路径及原始字节。"""
    rows = [line.split() for line in LOCK.read_text(encoding="utf-8").splitlines()]
    result = {}
    for package, (version, digest, files) in PINS.items():
        matches = [row for row in rows if row and row[0] == package]
        if (len(matches) != 1 or len(matches[0]) != 6
                or matches[0][1:3] != [version, "amd64"] or matches[0][4] != digest):
            raise ValueError(f"system.lock 与许可记录不匹配：{package}")
        for name, expected in files.items():
            data = (ASSETS / package / name).read_bytes()
            if sha256(data).hexdigest() != expected:
                raise ValueError(f"上游原文摘要不匹配：{package}/{name}")
            result[f"usr/share/doc/{package}/{name}"] = data
    return result
