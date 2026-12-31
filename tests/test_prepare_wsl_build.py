"""离线检查向导分片与成品，只在隔离副本运行组装命令，不执行 PowerShell 源码。"""

from codecs import BOM_UTF8
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
MODULES = Path("assets/windows/prepare-wsl")
BUILDER = Path("scripts/build_prepare_wsl.py")
MANIFEST = Path("files/packages.json")
OUTPUT = Path("Prepare-WSL.ps1")
TOKEN = b"@PACKAGES_SHA256@"


class PrepareWslBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="prepare-wsl.")))
        self.root = self.base / "src"
        self.modules = self.root / MODULES
        shutil.copytree(PROJECT / MODULES, self.modules, symlinks=True)
        self.parts = sorted(self.modules.iterdir())
        self.assertGreaterEqual(len(self.parts), 3)
        for part in self.parts:
            self.assertFalse(part.is_symlink(), part)
        for relative in (BUILDER, MANIFEST, OUTPUT):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PROJECT / relative, target)
        self.output = self.root / OUTPUT
        self.manifest = self.root / MANIFEST

    def build(self, mode, *, success=True):
        result = subprocess.run(
            [sys.executable, "-B", self.root / BUILDER, mode], cwd=self.base,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, f"{mode}: {result.stdout}{result.stderr}")

    def expected(self):
        source = b"\n".join(part.read_bytes() for part in self.parts)
        self.assertEqual(source.count(TOKEN), 1)
        self.assertIn(b"$expectedPackagesHash = '@PACKAGES_SHA256@'", source)
        return source.replace(TOKEN, hashlib.sha256(self.manifest.read_bytes()).hexdigest().encode())

    def assert_invalid_sources(self):
        before = self.output.read_bytes()
        for mode in ("--check", "--write"):
            self.build(mode, success=False)
            self.assertEqual(self.output.read_bytes(), before)

    def test_checked_in_bytes(self):
        for index, part in enumerate(self.parts):
            with self.subTest(part=part.name):
                self.assertRegex(part.name, r"^[0-9]{2}-.+\.ps1$")
                raw = part.read_bytes()
                raw.decode("utf-8")
                self.assertEqual(raw.startswith(BOM_UTF8), index == 0)
                self.assertNotIn(b"\r", raw)
                self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(self.output.read_bytes(), self.expected())
        self.build("--check")

    def test_check_compares_bytes_without_repairing_output(self):
        original = self.output.read_bytes()
        for changed in (original.removeprefix(BOM_UTF8), original.replace(b"\n", b"\r\n"), original + b"\n"):
            self.output.write_bytes(changed)
            self.build("--check", success=False)
            self.assertEqual(self.output.read_bytes(), changed)

    def test_module_edit_and_idempotent_write(self):
        before = self.output.read_bytes()
        part = self.parts[1]
        part.write_bytes("# 模拟修改\n".encode() + part.read_bytes())
        expected = self.expected()
        self.build("--check", success=False)
        self.assertEqual(self.output.read_bytes(), before)
        for _ in range(2):
            self.build("--write")
            self.assertEqual(self.output.read_bytes(), expected)
            self.build("--check")

    def test_regenerate_missing_output(self):
        self.output.unlink()
        self.build("--check", success=False)
        self.assertFalse(self.output.exists())
        self.build("--write")
        self.assertEqual(self.output.read_bytes(), self.expected())

    def test_manifest_binding_uses_raw_bytes(self):
        before = self.output.read_bytes()
        self.manifest.write_bytes(self.manifest.read_bytes() + b" \n")
        expected = self.expected()
        self.assertNotEqual(before, expected)
        self.build("--check", success=False)
        self.assertEqual(self.output.read_bytes(), before)
        self.build("--write")
        self.assertEqual(self.output.read_bytes(), expected)
        self.build("--check")

    def test_missing_module(self):
        self.parts[1].unlink()
        self.assert_invalid_sources()

    def test_extra_module(self):
        (self.modules / "99-extra.ps1").write_bytes("# 多余模块\n".encode())
        self.assert_invalid_sources()

    def test_renumbered_module_is_not_silently_reordered(self):
        part = self.parts[1]
        part.rename(self.modules / ("99-zz-" + part.name[3:]))
        self.assert_invalid_sources()

    def test_swapped_contents_with_unchanged_names(self):
        left, right = self.parts[1:3]
        original = left.read_bytes()
        left.write_bytes(right.read_bytes())
        right.write_bytes(original)
        self.assert_invalid_sources()

    def test_invalid_module_encoding_or_line_endings(self):
        first, second = self.parts[:2]
        for part, changed in (
            (first, first.read_bytes().removeprefix(BOM_UTF8)),
            (second, BOM_UTF8 + second.read_bytes()),
            (second, second.read_bytes().replace(b"\n", b"\r\n")),
        ):
            with self.subTest(module=part.name):
                original = part.read_bytes()
                part.write_bytes(changed)
                self.assert_invalid_sources()
                part.write_bytes(original)

    def test_external_module_symlink_even_with_identical_bytes(self):
        part = self.parts[1]
        outside = part.rename(self.base / "outside.ps1")
        part.symlink_to(outside)
        self.assert_invalid_sources()

    @unittest.skipUnless(shutil.which("pwsh"), "未安装 pwsh")
    def test_independent_module_syntax_and_boundaries(self):
        parser = r"""
$ErrorActionPreference = 'Stop'
$files = @(Get-ChildItem -File -Filter '*.ps1' | Sort-Object Name)
if ($files.Count -lt 3) { throw '模块不完整' }
for ($i = 0; $i -lt $files.Count; $i++) {
    $file = $files[$i]
    $text = [IO.File]::ReadAllText($file.FullName)
    $tokens = $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw "$file : $errors" }
    if (($null -ne $ast.ParamBlock) -ne ($i -eq 0)) { throw "$file : 参数块位置错误" }
    if ($ast.BeginBlock -or $ast.ProcessBlock -or $ast.DynamicParamBlock -or $ast.CleanBlock -or
        $ast.UsingStatements.Count -or $ast.EndBlock.Traps.Count) { throw "$file : 意外的顶层块" }
    $statements = @($ast.EndBlock.Statements | Where-Object {
        $_ -isnot [System.Management.Automation.Language.FunctionDefinitionAst]
    })
    if ($i -eq 0) {
        if ($ast.EndBlock.Statements.Count) { throw "$file : 首片只允许参数块" }
    } elseif ($i -eq $files.Count - 1) {
        if ($ast.EndBlock.Statements.Count -ne 1 -or $statements[0] -isnot [System.Management.Automation.Language.IfStatementAst] -or
            $statements[0].Extent.Text -notmatch '\$MyInvocation\.InvocationName\s+-ne\s+''\.''' -or
            $statements[0].Extent.Text -notmatch 'exit\s+\(Start-WslPreparation\s+@PSBoundParameters\)') {
            throw "$file : 缺少受保护的向导入口"
        }
    } elseif ($statements.Count -or !$ast.EndBlock.Statements.Count) {
        throw "$file : 中间片只允许函数定义，不能为空"
    }
}
"""
        result = subprocess.run(
            ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", parser],
            cwd=self.modules, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
