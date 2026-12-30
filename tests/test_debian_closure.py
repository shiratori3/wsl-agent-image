"""用 /usr/bin/python3 运行；不要求系统缓存或 APT 源。"""

import importlib.util
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
HAVE_APT = importlib.util.find_spec("apt_pkg") is not None


def package(**fields):
    return {"Version": "1", **fields}


@unittest.skipUnless(HAVE_APT, "离线关系检查需要 python3-apt")
class DebianClosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.check = runpy.run_path(str(ROOT / "lib/check_debian_closure.py"))

    def test_alternatives_providers_and_versions(self):
        packages = {
            "tool": package(Depends="missing | virtual (>= 1:2), interpreter:any",
                            **{"Pre-Depends": "runtime:amd64 (>> 2~rc1)"}),
            "provider": package(Provides="virtual (= 1:2)"),
            "unversioned": package(Provides="virtual"),
            "interpreter": package(**{"Multi-Arch": "allowed"}),
            "runtime": package(Version="2"),
        }
        graph = self.check["graph"]
        self.assertEqual(graph(packages)["tool"], {"provider", "interpreter", "runtime"})
        for name in ("provider", "runtime", "interpreter"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                graph({k: v for k, v in packages.items() if k != name})
        packages["interpreter"] = package()
        with self.assertRaises(ValueError):
            graph(packages)

    def test_conflicts_and_breaks(self):
        for key in ("Conflicts", "Breaks"):
            packages = {"aa": package(Provides="alias", **{key: "alias"}),
                        "bb": package(Provides="alias")}
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                self.check["graph"](packages)
            self.check["graph"]({"aa": packages["aa"]})

    def test_only_browser_exclusive_closure(self):
        packages = {
            "chromium": package(Depends="chromium-common, shared, private"),
            "chromium-common": package(),
            "chromium-sandbox": package(),
            "private": package(Depends="chromium-common"),
            "base": package(Depends="shared"),
            "shared": package(),
            "libatomic1": package(),
        }
        roots = {"base", "chromium", "chromium-sandbox", "libatomic1"}
        removal = self.check["removal"]
        self.assertEqual(removal(packages, roots, {"base"}, True), self.check["BROWSER"] | {"private"})
        with self.assertRaisesRegex(ValueError, "孤立包"):
            removal(dict(packages, unrelated=package()), roots, {"base"}, True)
        with self.assertRaisesRegex(ValueError, "WSL"):
            removal(packages, roots, {"base", "chromium"}, True)
        packages["shared"]["Depends"] = "chromium-common"
        with self.assertRaisesRegex(ValueError, "仍依赖"):
            removal(packages, roots, {"base"}, True)

    def test_reject_changed_previous_lock_before_reading_cache(self):
        with self.assertRaisesRegex(ValueError, "摘要"):
            self.check["prune"](b"changed", None, True)
