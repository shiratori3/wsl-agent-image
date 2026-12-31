"""只读检查 Ubuntu 源码工作流，不调用 GitHub 或下载源码。"""

from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ubuntu-sources.yml"


class NobleWorkflowTests(unittest.TestCase):
    def test_manual_read_only(self):
        text = WORKFLOW.read_text()
        self.assertEqual(re.findall(r"^([a-z]+):", text, re.M),
                         ["name", "on", "permissions", "concurrency", "jobs"])
        self.assertEqual(text.split("\non:\n")[1].split("\npermissions:")[0].splitlines()[0],
                         "  workflow_dispatch:")
        self.assertEqual(re.findall(r"^  ([\w-]+):", text, re.M),
                         ["workflow_dispatch", "contents", "group", "cancel-in-progress", "audit"])
        self.assertIn("permissions:\n  contents: read\n", text)
        self.assertNotRegex(text, r"(?i)token|secrets\.|write|upload|gh release|publish|pull_request")
        self.assertEqual(re.findall(r"uses: (\S+)", text),
                         ["actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"])
        for guard in ("github.event_name == 'workflow_dispatch'", "github.ref == 'refs/heads/main'",
                      "github.ref_protected", "github.repository == 'shiratori3/wsl-agent-image'",
                      "github.workflow_sha == github.sha", "ref: ${{ github.sha }}",
                      "persist-credentials: false", '[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]',
                      "github.workflow_ref == 'shiratori3/wsl-agent-image/.github/workflows/ubuntu-sources.yml@refs/heads/main'"):
            self.assertIn(guard, text)

    def test_audit_by_default_and_ephemeral_pack(self):
        text = WORKFLOW.read_text()
        self.assertRegex(text, r"pack:\n +description: .+\n +type: boolean\n +required: true\n +default: false\n")
        first, last = text.split("        if: inputs.pack == true\n")
        self.assertEqual(text.count("run: |"), 2)
        self.assertEqual(re.findall(r"python3 -IBS lib/noble_sources_release.py (.+)", first), ["audit"])
        self.assertNotIn("fetch-and-pack", first)
        self.assertEqual(re.findall(r"python3 -IBS lib/noble_sources_release.py (.+)", last), [
            'fetch-and-pack --output "$work/output"', 'verify-local --directory "$work/output"'])
        self.assertIn('mktemp -d "$RUNNER_TEMP/noble-sources.XXXXXXXX"', last)
        self.assertIn('trap \'rm -rf -- "$work"\' EXIT', last)
        for block in text.split("run: |\n")[1:]:
            script = "\n".join(line for line in block.splitlines() if line.startswith(" " * 10))
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)
