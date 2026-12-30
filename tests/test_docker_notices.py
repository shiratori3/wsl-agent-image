"""离线核对公开 Core 的 Docker 许可补件。"""

from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
notices = runpy.run_path(str(ROOT / "lib/docker_notices.py"))["notices"]


class DockerNoticesTests(unittest.TestCase):
    def test_exact_upstream_files(self):
        expected = {}
        for package in ("docker-buildx-plugin", "docker-ce", "docker-ce-cli", "docker-compose-plugin"):
            names = ("LICENSE",) if package == "docker-buildx-plugin" else ("LICENSE", "NOTICE")
            for name in names:
                expected[f"usr/share/doc/{package}/{name}"] = (
                    ROOT / "assets/docker-notices" / package / name
                ).read_bytes()
        self.assertEqual(notices(), expected)

    def test_lock_drift(self):
        lock = (ROOT / "lib/system.lock").read_text(encoding="utf-8")
        row = next(line for line in lock.splitlines() if line.startswith("docker-ce "))
        for replacement in ("", row + "\n" + row, row.replace(row.split()[1], "new"),
                            row.replace(row.split()[4], "0" * 64)):
            with self.subTest(replacement=replacement), patch.object(
                Path, "read_text", return_value=lock.replace(row, replacement)
            ), self.assertRaisesRegex(ValueError, "docker-ce"):
                notices()

    def test_corrupt_text(self):
        with patch.object(Path, "read_bytes", return_value=b"404: Not Found"):
            with self.assertRaisesRegex(ValueError, "摘要"):
                notices()
