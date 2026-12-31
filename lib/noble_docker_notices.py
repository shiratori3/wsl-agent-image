"""独立核对 Noble 的五个 Docker 包；仅复用同版上游原文的摘要和文件。"""

from hashlib import sha256
from pathlib import Path
import runpy


LIB = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(LIB / "targets.py"))
UPSTREAM = runpy.run_path(str(LIB / "docker_notices.py"))
PINS = {
    "containerd.io": ("2.4.3-1~ubuntu.24.04~noble",
                      "ae3acbe649ceb2bb957d4267a6bc685e40f601370d7aff06d82af340b57ab044"),
    "docker-buildx-plugin": ("0.39.1-1~ubuntu.24.04~noble",
                             "a9ecd4ab59dbd52f395d07712a840bc7d145c5f8bec4880d5531e0443aeceba5"),
    "docker-ce": ("5:29.10.2-1~ubuntu.24.04~noble",
                  "bb6a19b365f9ee2dd41f1498ae097c89b81bbaab32c0823567b9bd4e7ea15ace"),
    "docker-ce-cli": ("5:29.10.2-1~ubuntu.24.04~noble",
                      "343ce3454629bf143d9a5f7adf0ada035e0cedfd77fd27c84fa0365fcfac4ff8"),
    "docker-compose-plugin": ("5.8.1-1~ubuntu.24.04~noble",
                              "9929835b00e60dadf2e8e7b843c2cd3fc3920cc3ea7148db4d1f15c9287eae10"),
}
# 来自上述 containerd.io 原包；须在 Core、种子及装配后原样保留，不作为补件写入。
COPYRIGHT = "usr/share/doc/containerd.io/copyright"
COPYRIGHT_SHA256 = "75117cb25ae194921521e457ddd0575f29a2e1ba14de1b075f3b92dcc5b98671"


def notices():
    rows = [line.split() for line in TARGETS["system_lock"]("ubuntu-24.04")]
    if len(rows) != 554 or UPSTREAM["PINS"].keys() != PINS.keys() - {"containerd.io"}:
        raise ValueError("Ubuntu 系统锁或 Docker 原文清单变化")
    result = {}
    for package, (version, digest) in PINS.items():
        matches = [row for row in rows if row and row[0] == package]
        if (len(matches) != 1 or len(matches[0]) != 6
                or matches[0][1:5] != [version, "amd64", "manual", digest]):
            raise ValueError(f"Ubuntu 系统锁与许可记录不符：{package}")
        if package == "containerd.io":
            continue
        original, _, files = UPSTREAM["PINS"][package]
        if original.split("~", 1)[0] != version.split("~", 1)[0]:
            raise ValueError(f"上游版本不符：{package}")
        for name, expected in files.items():
            data = (UPSTREAM["ASSETS"] / package / name).read_bytes()
            if sha256(data).hexdigest() != expected:
                raise ValueError(f"上游原文摘要不匹配：{package}/{name}")
            result[f"usr/share/doc/{package}/{name}"] = data
    if len(result) != 7:
        raise ValueError("需要七份 Docker 许可与通知")
    return result
