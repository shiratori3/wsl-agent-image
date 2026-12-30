"""不触网验证手动源码发布的权限、草稿和最终附件门禁。"""

import hashlib
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
P = runpy.run_path(str(ROOT / "lib/debian_sources_publish.py"))
REV = "f" * 40


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))
        self.assets = {}
        for name in P["ASSETS"]:
            data = name.encode()
            (self.directory / name).write_bytes(data)
            self.assets[name] = len(data), hashlib.sha256(data).hexdigest()
        self.enterContext(patch.dict(P["ASSETS"], self.assets))
        self.calls = []
        self.items = []

    def api(self, method, route, data=None, *, asset=None):
        self.calls.append((method, route))
        if route == "/branches/main":
            return {"protected": True, "commit": {"sha": REV}}
        if route == "/git/matching-refs/tags/" + P["TAG"]:
            return []
        if route == "/git/ref/tags/" + P["TAG"]:
            return {"object": {"sha": P["BASE"]}}
        if route == "/releases":
            self.assertIs(data["draft"], True)
            self.record = dict(data, id=123)
        elif asset:
            self.assertEqual(route, "/releases/123/assets?name=" + asset)
            payload = data.read()
            item = dict(name=asset, state="uploaded", digest="sha256:" + hashlib.sha256(payload).hexdigest(),
                        size=len(payload))
            self.items.append(item)
            return item
        else:
            self.assertEqual(route, "/releases/123")
            if method == "PATCH":
                self.assertEqual(data, {"draft": False, "make_latest": "false"})
                self.record.update(data)
        return dict(self.record, assets=list(self.items))

    def test_draft_first_and_check_tag_after_publication(self):
        P["publish"](self.directory, REV, self.api)
        self.assertEqual(len(self.items), 3)
        self.assertEqual(self.calls[-3:], [("GET", "/releases/123"), ("PATCH", "/releases/123"),
                                          ("GET", "/git/ref/tags/" + P["TAG"])])

    def test_no_publication_on_uncertain_status(self):
        def altered(method, route, *args, **kwargs):
            result = self.api(method, route, *args, **kwargs)
            if route == "/branches/main" and case == "moved" and self.items:
                result["commit"]["sha"] = P["BASE"]
            if route.startswith("/git/matching-refs/") and case == "tag":
                return [{}]
            if "asset" in kwargs and case == "timeout":
                raise TimeoutError
            if "asset" in kwargs and case == "digest":
                result["digest"] = "sha256:" + "0" * 64
            if method == "GET" and route == "/releases/123":
                if case == "missing":
                    result["assets"].pop()
                if case == "duplicate":
                    result["assets"][0] = result["assets"][1]
                if case == "draft":
                    result["draft"] = False
                if case in ("body", "name"):
                    result[case] = "并发修改"
                if case in ("size", "state", "checksum"):
                    key = "digest" if case == "checksum" else case
                    result["assets"][0][key] = None
            return result

        for case in ("tag", "moved", "timeout", "digest", "missing", "duplicate", "draft",
                     "size", "state", "checksum", "body", "name"):
            self.items.clear()
            self.calls.clear()
            with self.subTest(case=case), self.assertRaises((ValueError, TimeoutError)):
                P["publish"](self.directory, REV, altered)
            self.assertNotIn("PATCH", [method for method, _ in self.calls])

    def test_local_content_checked_before_api(self):
        file = self.directory / P["ARCHIVE"]
        file.write_bytes(b"x" * file.stat().st_size)
        with self.assertRaises(ValueError):
            P["publish"](self.directory, REV, self.api)
        self.assertFalse(self.calls)

    def test_workflow_and_source(self):
        text = (ROOT / ".github/workflows/debian-sources.yml").read_text()
        self.assertEqual(text.count("persist-credentials: false"), 1)
        self.assertNotIn("upload-artifact", text)
        self.assertEqual(text.count("contents: write"), 1)
        self.assertEqual(text.count("github.token"), 1)
        self.assertNotIn("secrets.", text)
        self.assertIn("workflow_dispatch:", text)
        self.assertLess(text.index("verify-local"), text.index("GITHUB_TOKEN"))
        self.assertLess(text.index("GITHUB_TOKEN"), text.index("verify-release"))
        env = dict(GITHUB_REPOSITORY=P["REPO"], GITHUB_REF="refs/heads/main", GITHUB_REF_PROTECTED="true",
                   GITHUB_WORKFLOW_REF=P["REPO"] + "/.github/workflows/debian-sources.yml@refs/heads/main",
                   GITHUB_SHA=REV, GITHUB_WORKFLOW_SHA=REV, GITHUB_EVENT_NAME="workflow_dispatch",
                   GITHUB_RUN_ATTEMPT="1", SOURCES_REVIEWED="true", GITHUB_WORKSPACE=str(ROOT))
        for key in env:
            with self.subTest(key=key), self.assertRaises(ValueError):
                P["source"]({**env, key: "other"})
        with patch("subprocess.check_output", side_effect=[REV.encode(), b"", b"",
                                                         (ROOT / "lib/system.lock").read_bytes()]):
            self.assertEqual(P["source"](env), REV)
