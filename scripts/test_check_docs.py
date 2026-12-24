"""Offline fixtures for scripts/check_docs.py. Run with python -IB."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

CHECK = Path(__file__).with_name("check_docs.py")


class LocalLinks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        (self.root / "docs").mkdir(parents=True)

    def add(self, path, content=""):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def run_check(self, success):
        result = subprocess.run(
            [sys.executable, "-IB", str(CHECK), "--root", str(self.root)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(
            result.returncode, 0 if success else 1, result.stdout + result.stderr
        )
        return result.stdout

    def test_document_types_and_unicode(self):
        self.add("README.zh-CN.md", "[入门](<docs/开始 阅读.md#初次-登录>)")
        self.add(
            "docs/开始 阅读.md",
            "## 初次 登录\n![截图](图%20片.png)\n[资料][1]\n[1]: <主页.html#试用>",
        )
        self.add("docs/图 片.png")
        self.add(
            "docs/主页.html",
            '<h1 id="试用">示例</h1>\n<a href="#试用">回顶</a><img src="图%20片.png?v=1">',
        )
        self.add("CLAUDE.md", f"[页面]({quote('docs/主页.html#试用', safe='/#')})")
        self.add("AGENTS.md", '<a href="docs/主页.html#试用">试用</a>')
        self.add("CONTRIBUTING.md", '[文档](docs/)\n[参考](docs/ref(1).txt "来源")')
        self.add("docs/ref(1).txt")
        result = self.run_check(True)
        self.assertIn("files=6", result)
        self.assertIn("anchors=5", result)

    def test_missing_assets_and_fragments(self):
        self.add(
            "README.md",
            "[ok](docs/view.html#alias)\n[bad](docs/view.html#missing)\n![img](never.png)",
        )
        self.add(
            "docs/view.html",
            '<a name="alias"></a>\n<a href="#bad">bad</a>\n<script src="missing.js"></script>',
        )
        self.add("docs/extra/note.md", "[same](#oops)")
        result = self.run_check(False)
        for key in [
            "README.md:2",
            "README.md:3",
            "docs/view.html:2",
            "docs/view.html:3",
            "docs/extra/note.md:1",
            "never.png",
            "missing.js",
            "errors=5",
        ]:
            self.assertIn(key, result)

    def test_examples_and_application_routes(self):
        self.add(
            "README.md",
            """[跳转](#)
[外部](https://example.invalid/test)
[工作台](/workbench?charts=1)
[探针](/health/ready)
[接口](/api/v2/research/daily)
`[示例](hidden.md)`
<!-- [隐藏](hidden.md) -->
```md
[样例](unavailable)
```
~~~
<img src="missing">
~~~
    [缩进示例](hidden)
""",
        )
        self.add(
            "docs/route.html",
            """<a href="#roadmap-3">3</a><section data-road="roadmap-3"></section>
<script>const demo = '<img src="not-real.png">';</script>""",
        )
        result = self.run_check(True)
        self.assertIn("runtime=3", result)
        self.assertIn("external=1", result)
        self.assertIn("placeholders=1", result)

    def test_reject_absolute_and_escape(self):
        self.add("../outside.md")
        (self.root / "docs/linked").symlink_to(self.root.parent)
        self.add(
            "docs/unsafe.md",
            rf"""[abs](/Users/{"example"}/notes)
[win](C:\Users\example\notes)
[home](~/notes)
[encoded](%2Ftmp/notes)
[local](file:///home/{"user"}/notes)
[escape](../../outside.md)
[symlink](linked/outside.md)
[traversal](/workbench/%2e%2e/secret)""",
        )
        result = self.run_check(False)
        self.assertIn("errors=8", result)
        self.assertEqual(result.count("outside repository"), 2)

    def test_only_scoped_files(self):
        self.add("README.md", "[重复](#相同-1)\n## 相同\n## 相同")
        self.add("elsewhere/note.md", "[unrelated](missing.md)")
        self.add("docs/guide.html", '<a href="../README.md#相同"></a>')
        self.assertIn("files=2", self.run_check(True))


if __name__ == "__main__":
    unittest.main()
